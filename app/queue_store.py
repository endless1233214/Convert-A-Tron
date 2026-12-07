"""Serialized durable queue metadata, execution claims and reconciliation."""
from __future__ import annotations

import asyncio
import errno
import hashlib
import hmac
import json
import os
import shutil
import re
import secrets
import sqlite3
import stat
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Event

from . import config
from .image_options import parse_options
from .archive_formats import split_compound_suffix
from .registry import EDGES_BY_ID, name_hint, options_for, public_edge

from .queue_storage import DB_PAGES, MIB, PAGE_SIZE, QueueMounts, fs_bytes, sync_directory, verify_input
from .recovery_fence import Lifetime, _identifier

APPLICATION_ID = 0x43415451
SCHEMA_VERSION = 3
POLICY = 'retained-v1'
OPTIONS_POLICY = 'retained-v2:'
RESULT_TTL = 3600
ACTIVE = ('identifying', 'running')
WAITING = ('uploaded', 'ready', 'queued', 'interrupted')
MAX_OWNERS = 64
MAX_OPERATIONS = 256
MAX_OWNER_INTAKE_OPERATIONS = 64
MAX_MUTATIONS = 256
MAX_OWNER_MUTATIONS = 32
MUTATION_TTL = 15 * 60
MAX_JOBS = 32
MAX_OWNER_JOBS = 8
MAX_INTAKES = 4
MAX_OWNER_INTAKES = 2
SESSION_TTL = 24 * 3600
INPUT_TTL = 15 * 60
OPERATION_TTL = 3600
TOMBSTONE_TTL = 15 * 60
PROOF = re.compile(r"[A-Za-z0-9_-]{43}")

SCHEMA = """
CREATE TABLE queue_meta (id INTEGER PRIMARY KEY CHECK(id=1), store TEXT NOT NULL,
    epoch TEXT NOT NULL, last_time INTEGER NOT NULL);
CREATE TABLE owners (id TEXT PRIMARY KEY, expires INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE credentials (owner TEXT PRIMARY KEY REFERENCES owners ON DELETE CASCADE,
    digest BLOB UNIQUE NOT NULL CHECK(length(digest)=32));
CREATE TABLE batches (id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES owners, created INTEGER NOT NULL,
    UNIQUE(owner,id));
CREATE TABLE jobs (id TEXT PRIMARY KEY, owner TEXT NOT NULL, batch TEXT NOT NULL, ordinal INTEGER NOT NULL,
    name TEXT NOT NULL CHECK(length(name)<=100), state TEXT NOT NULL DEFAULT 'uploaded'
      CHECK(state IN ('uploaded','identifying','ready','queued','running','completed','failed','cancelled',
      'interrupted','expired')), expires INTEGER NOT NULL,
    UNIQUE(batch,ordinal), UNIQUE(owner,id), FOREIGN KEY(owner,batch) REFERENCES batches(owner,id));
CREATE TABLE attempts (job TEXT NOT NULL REFERENCES jobs ON DELETE CASCADE, number INTEGER NOT NULL CHECK(number>0),
    generation TEXT NOT NULL UNIQUE, epoch TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('probe','convert')),
    lease_until INTEGER NOT NULL, ended INTEGER, PRIMARY KEY(job,number));
CREATE UNIQUE INDEX attempts_live ON attempts(job) WHERE ended IS NULL;
CREATE TABLE operations (id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES owners, method TEXT NOT NULL,
    operation TEXT NOT NULL, target TEXT NOT NULL, key TEXT NOT NULL, part_count INTEGER NOT NULL,
    body_bytes INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('receiving','accepted','failed')),
    batch TEXT, expires INTEGER NOT NULL, UNIQUE(owner,method,operation,target,key),
    FOREIGN KEY(owner,batch) REFERENCES batches(owner,id));
CREATE TABLE storage_entries (id TEXT PRIMARY KEY, owner TEXT REFERENCES owners,
    operation TEXT REFERENCES operations, job TEXT, object_key TEXT UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('incoming','input','workspace','publication','result','quarantine')),
    bytes INTEGER NOT NULL CHECK(bytes>=0), charge INTEGER NOT NULL CHECK(charge>=bytes),
    digest TEXT CHECK(digest IS NULL OR length(digest)=64), cleanup INTEGER NOT NULL DEFAULT 0 CHECK(cleanup IN (0,1)),
    FOREIGN KEY(owner,job) REFERENCES jobs(owner,id));
CREATE INDEX storage_cleanup ON storage_entries(cleanup);
CREATE INDEX jobs_owner ON jobs(owner,state);
"""

MIGRATION_2 = (
    "ALTER TABLE queue_meta ADD COLUMN stage TEXT NOT NULL DEFAULT 'probe'",
    "ALTER TABLE queue_meta ADD COLUMN enqueue_seq INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE owners ADD COLUMN dispatched INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE jobs ADD COLUMN cancel_reason TEXT",
    "ALTER TABLE jobs ADD COLUMN detected TEXT",
    "ALTER TABLE jobs ADD COLUMN edge TEXT",
    "ALTER TABLE jobs ADD COLUMN output TEXT",
    "ALTER TABLE jobs ADD COLUMN policy TEXT",
    "ALTER TABLE jobs ADD COLUMN queued_at INTEGER",
    "ALTER TABLE jobs ADD COLUMN queue_order INTEGER",
    "ALTER TABLE jobs ADD COLUMN failure TEXT",
    "ALTER TABLE jobs ADD COLUMN retry_used INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE attempts ADD COLUMN edge TEXT",
    "ALTER TABLE storage_entries ADD COLUMN generation TEXT",
    "ALTER TABLE storage_entries ADD COLUMN epoch TEXT",
    "ALTER TABLE storage_entries ADD COLUMN edge TEXT",
    "CREATE INDEX jobs_dispatch ON jobs(state,owner,queue_order)",
)


JOB_TRANSITION = """
CREATE TRIGGER job_transition BEFORE UPDATE OF state ON jobs
WHEN NEW.state IS NOT OLD.state AND NOT (
    (OLD.state='uploaded' AND NEW.state IN ('identifying','cancelled','expired')) OR
    (OLD.state='identifying' AND NEW.state IN ('ready','failed','cancelled','interrupted')) OR
    (OLD.state='ready' AND NEW.state IN ('queued','cancelled','expired')) OR
    (OLD.state='queued' AND NEW.state IN ('running','failed','cancelled','expired')) OR
    (OLD.state='running' AND NEW.state IN ('completed','failed','cancelled','interrupted')) OR
    (OLD.state='interrupted' AND NEW.state IN ('uploaded','queued','cancelled','expired')) OR
    (OLD.state='completed' AND NEW.state IN ('failed','expired')) OR
    (OLD.state IN ('failed','cancelled') AND NEW.state='expired'))
BEGIN SELECT RAISE(ABORT,'invalid job transition'); END;
"""
MUTATIONS_SCHEMA = """
CREATE TABLE mutations (
    owner TEXT NOT NULL REFERENCES owners ON DELETE CASCADE,
    method TEXT NOT NULL, operation TEXT NOT NULL, target TEXT NOT NULL, key TEXT NOT NULL,
    fingerprint TEXT NOT NULL CHECK(length(fingerprint)=64), receipt TEXT NOT NULL,
    expires INTEGER NOT NULL, PRIMARY KEY(owner,method,operation,target,key));
"""


class QueueError(Exception):
    def __init__(self, status: int, message: str, **details):
        super().__init__(message)
        self.status = status
        self.details = details


def proof_digest(owner: str, proof: str) -> bytes:
    return hashlib.sha256(f"convert-a-tron/queue/browser/v1\0{owner}\0{proof}".encode("ascii")).digest()


def charge(size: int) -> int:
    # One filesystem block for metadata plus rounded allocated file data.
    return ((size + PAGE_SIZE - 1) // PAGE_SIZE + 1) * PAGE_SIZE


class QueueStore:
    def __init__(self, mounts: QueueMounts, *, fault=None, clock=time.time, monotonic=time.monotonic):
        self.mounts = mounts
        self.clock = clock
        self.monotonic = monotonic
        self.wall_anchor = None
        self.last_persisted = 0
        self.pins = {}
        self.result_limit = 0
        self.fault = fault or (lambda _: None)
        self.thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="queue-store")
        self.pending = 0
        self.copy_claims: set[str] = set()
        self.stack = ExitStack()
        self.db: sqlite3.Connection | None = None

    async def call(self, function, *args, critical: bool = False):
        # Calls are submitted by the ASGI loop. Bounded intake finalizers and shutdown can drain.
        if self.pending >= 32 and not critical:
            raise QueueError(503, "Queue metadata busy")
        pending = asyncio.get_running_loop().run_in_executor(self.thread, function, *args)
        self.pending += 1
        pending.add_done_callback(self._release_call)
        return await asyncio.shield(pending)

    def _release_call(self, _future):
        self.pending -= 1

    def open(self, initialize: bool = False, recovery: bool = False) -> None:
        try:
            identity = self.stack.enter_context(self.mounts.open(initialize=initialize))
            self.fault("mount_identity")
            self.lifetime = self.stack.enter_context(Lifetime.open(self.mounts.control, identity=identity,
                                                                 initialize=initialize, recovery=recovery))
            self.fault("epoch_committed")
            path = self.mounts.control / "queue.sqlite"
            if not initialize:
                for candidate in (path, path.with_name("queue.sqlite-journal")):
                    try:
                        info = candidate.lstat()
                    except FileNotFoundError:
                        if candidate == path:
                            raise RuntimeError("Durable queue database is missing") from None
                        continue
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                            or info.st_nlink != 1 or info.st_mode & 0o077):
                        raise RuntimeError("Unsafe queue database or journal")
            else:
                from .queue_storage import private_file
                os.close(private_file(path))
            self.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=2)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=2000")
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA secure_delete=ON")
            self.db.execute("PRAGMA temp_store=MEMORY")
            if initialize:
                self.db.execute(f"PRAGMA page_size={PAGE_SIZE}")
            if (self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete"
                    or self.db.execute("PRAGMA page_size").fetchone()[0] != PAGE_SIZE
                    or self.db.execute(f"PRAGMA max_page_count={DB_PAGES}").fetchone()[0] != DB_PAGES):
                raise RuntimeError("Unsupported SQLite storage settings")
            self.db.execute("PRAGMA synchronous=EXTRA")
            if initialize:
                self.db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
                try:
                    self.db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                    self.db.execute("PRAGMA user_version=1")
                    self.db.execute("INSERT INTO queue_meta VALUES(1,?,?,?)", (identity, self.lifetime.epoch, self.now()))
                    self.fault("schema_before_commit")
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                    raise
                sync_directory(self.mounts.control)
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if (self.db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                    or version not in (1, 2, SCHEMA_VERSION)
                    or self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                    or self.db.execute("PRAGMA foreign_key_check").fetchone() is not None):
                raise RuntimeError("Unsupported or inconsistent queue schema")
            row = self.db.execute("SELECT * FROM queue_meta WHERE id=1").fetchone()
            if row is None or row["store"] != identity or row["last_time"] > self.now() + 5:
                raise RuntimeError("Queue identity or clock is inconsistent")
            self.last_persisted = row['last_time']
            self.wall_anchor = (max(self.clock(), self.last_persisted), self.monotonic())
            with self.transaction():
                if version == 1:
                    self.migrate_v1()
                if version < 3:
                    self.db.execute("DROP TRIGGER IF EXISTS job_transition")
                    self.db.execute(JOB_TRANSITION)
                    self.db.execute(MUTATIONS_SCHEMA)
                    self.db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
                    self.fault('batch_migration_before_commit')
                self.db.execute("UPDATE queue_meta SET epoch=? WHERE id=1", (self.lifetime.epoch,))
            data_capacity, _ = fs_bytes(self.mounts.data)
            workspace_capacity, _ = fs_bytes(self.mounts.workspace)
            self.result_limit = min(config.MAX_OUTPUT_MB, workspace_capacity // (3 * MIB),
                                    data_capacity // (4 * MIB)) * MIB
            if self.result_limit < MIB:
                raise RuntimeError('Workspace and result capacity are too small')
            self.reconcile()
            self.sweep()
        except BaseException:
            self.close(clean=False)
            raise

    def close(self, clean: bool = True) -> None:
        try:
            if self.db is not None:
                self.db.close()
                self.db = None
            if clean and hasattr(self, "lifetime"):
                self.lifetime.finish()
        finally:
            self.stack.close()

    def migrate_v1(self) -> None:
        for statement in MIGRATION_2:
            self.db.execute(statement)
        # V1 had no public result route or scheduler. Derive the signature in the
        # fixture-only completed case by binding no new authority to those results.
        self.db.execute("UPDATE jobs SET failure='previous_policy' WHERE state='completed' AND output IS NULL")
        self.fault('migration_before_commit')

    def now(self) -> int:
        raw = self.clock()
        if self.wall_anchor is None:
            return int(raw)
        wall, then = self.wall_anchor
        tick = self.monotonic()
        floor = wall + (tick - then)
        if raw + 5 < floor:
            raise QueueError(503, 'Queue clock is inconsistent')
        if raw > floor:
            self.wall_anchor = (raw, tick)
        return int(max(raw, floor))

    @contextmanager
    def transaction(self):
        self.lifetime.require_active()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            now = self.now()
            if now > self.last_persisted:
                self.db.execute('UPDATE queue_meta SET last_time=? WHERE id=1', (now,))
            self.db.commit()
            self.last_persisted = max(self.last_persisted, now)
        except BaseException:
            self.db.rollback()
            raise

    def authorize(self, owner: str, proof: bytes) -> None:
        now = self.now()
        if not self.db.in_transaction and now > self.last_persisted:
            with self.transaction():
                pass
        row = self.db.execute("""SELECT digest FROM credentials JOIN owners ON owners.id=credentials.owner
            WHERE credentials.owner=? AND owners.expires>? AND owners.revoked=0""", (owner, now)).fetchone()
        if row is None or not hmac.compare_digest(row["digest"], proof):
            raise QueueError(404, "Queue record unavailable")

    def has_control_headroom(self) -> bool:
        state = os.statvfs(self.mounts.control)
        return state.f_bavail * state.f_frsize >= 2 * DB_PAGES * PAGE_SIZE + 4 * MIB and state.f_favail >= 16

    def control_headroom(self) -> None:
        if not self.has_control_headroom():
            raise QueueError(507, "Queue control storage is at capacity")

    def browser_sessions(self, credentials: dict[str, bytes]) -> tuple[list[str], list[str]]:
        owners, stale = [], []
        for owner, digest in credentials.items():
            try:
                self.authorize(owner, digest)
            except QueueError as exc:
                if exc.status != 404:
                    raise
                stale.append(owner)
            else:
                owners.append(owner)
        return owners, stale

    def create_owner(self) -> tuple[str, str, int]:
        self.control_headroom()
        owner, proof, expires = uuid.uuid4().hex, secrets.token_urlsafe(32), self.now() + SESSION_TTL
        with self.transaction():
            now = self.now()
            active = self.db.execute("SELECT count(*) FROM owners WHERE revoked=0 AND expires>?", (now,)).fetchone()[0]
            total = self.db.execute("SELECT count(*) FROM owners").fetchone()[0]
            if active >= MAX_OWNERS or total >= 2 * MAX_OWNERS:
                raise QueueError(429, "Queue sessions are at capacity")
            self.db.execute("INSERT INTO owners(id,expires) VALUES(?,?)", (owner, expires))
            self.db.execute("INSERT INTO credentials VALUES(?,?)", (owner, proof_digest(owner, proof)))
        return owner, proof, expires

    def _usage(self, owner: str | None) -> tuple[int, int, int, int]:
        clause = " WHERE owner=?" if owner else ""
        params = (owner,) if owner else ()
        suffix = " AND owner=?" if owner else ""
        used = self.db.execute("SELECT coalesce(sum(charge),0) FROM storage_entries WHERE kind!='workspace'" + suffix,
                               params).fetchone()[0]
        jobs = self.db.execute("SELECT count(*) FROM jobs" + clause, params).fetchone()[0]
        predicate = " AND owner=?" if owner else ""
        rows = self.db.execute("SELECT count(*),coalesce(sum(part_count),0) FROM operations "
                               "WHERE status='receiving'" + predicate, params).fetchone()
        return used, jobs, rows[0], rows[1]

    def unwritten_data(self) -> int:
        total = 0
        for row in self.db.execute("SELECT * FROM storage_entries WHERE kind IN ('incoming','publication')"):
            if row['kind'] == 'incoming':
                paths = (self.mounts.data / group / row['operation'] for group in ('incoming','objects'))
                seen = {}
                for path in paths:
                    try:
                        for item in path.iterdir():
                            info = item.stat(follow_symlinks=False)
                            seen[info.st_dev, info.st_ino] = info.st_blocks * 512
                    except FileNotFoundError:
                        pass  # A concurrent intake may have renamed the group.
                allocated = sum(seen.values())
            else:
                base = self.mounts.data / 'results' / row['object_key']
                allocated = 0
                for path in (base.with_suffix('.partial'), base):
                    try:
                        allocated = max(allocated, path.stat(follow_symlinks=False).st_blocks * 512)
                    except FileNotFoundError:
                        pass
            total += max(0, row['charge'] - allocated)
        return total

    def _operation(self, owner: str, target: str, key: str):
        return self.db.execute("""SELECT * FROM operations WHERE owner=? AND method='POST'
            AND operation='intake' AND target=? AND key=?""", (owner, target, key)).fetchone()

    def operation(self, owner: str, proof: bytes, target: str, key: str) -> dict:
        self.authorize(owner, proof)
        row = self._operation(owner, target, key)
        if row is None:
            raise QueueError(404, "Queue record unavailable")
        return {"id": row["id"], "status": row["status"], "batch": row["batch"]}

    def reserve(self, owner: str, proof: bytes, target: str, key: str, count: int, limit: int) -> dict:
        with self.transaction():
            self.authorize(owner, proof)
            row = self._operation(owner, target, key)
            if row is not None:
                if row["part_count"] != count or row["body_bytes"] != limit:
                    raise QueueError(409, "Idempotency key belongs to a different request")
                return {"id": row["id"], "status": row["status"], "batch": row["batch"], "replayed": True}
            self.control_headroom()
            used, jobs, reservations, provisional = self._usage(None)
            owner_bytes, owned, owner_reservations, owner_provisional = self._usage(owner)
            total_operations, owner_operations = self.db.execute(
                "SELECT count(*),coalesce(sum(owner=?),0) FROM operations", (owner,)).fetchone()
            if (jobs + provisional + count > MAX_JOBS or owned + owner_provisional + count > MAX_OWNER_JOBS
                    or reservations >= MAX_INTAKES or owner_reservations >= MAX_OWNER_INTAKES
                    or total_operations >= MAX_OPERATIONS or owner_operations >= MAX_OWNER_INTAKE_OPERATIONS):
                raise QueueError(429, "Queue intake is at capacity")
            reserved = charge(limit) + count * PAGE_SIZE * 2
            capacity, free = fs_bytes(self.mounts.data)
            budget = min(self.mounts.data_limit, capacity) * 9 // 10
            inodes = os.statvfs(self.mounts.data).f_favail
            headroom = charge(self.result_limit)
            outstanding = self.unwritten_data()
            _, free = fs_bytes(self.mounts.data)
            if (used + reserved + headroom > budget or owner_bytes + reserved + headroom > budget * 3 // 4
                    or reserved + outstanding + headroom > free or inodes < count + 16):
                raise QueueError(507, "Queue storage is at capacity")
            op = uuid.uuid4().hex
            self.db.execute("INSERT INTO operations VALUES(?,?, 'POST','intake',?,?,?,?, 'receiving',NULL,?)",
                            (op, owner, target, key, count, limit, self.now() + OPERATION_TTL))
            self.db.execute("""INSERT INTO storage_entries(id,owner,operation,kind,bytes,charge)
                VALUES(?,?,?,'incoming',?,?)""", (op, owner, op, limit, reserved))
        self.fault("reservation_committed")
        return {"id": op, "status": "receiving", "batch": None, "replayed": False}

    def accept(self, owner: str, proof: bytes, op: str, files: list[tuple[str, int, str]]) -> str:
        batch = uuid.uuid4().hex
        with self.transaction():
            self.authorize(owner, proof)
            row = self.db.execute("SELECT * FROM operations WHERE id=? AND owner=? AND status='receiving'",
                                  (op, owner)).fetchone()
            receipt = self.db.execute("SELECT charge FROM storage_entries WHERE id=? AND kind='incoming'", (op,)).fetchone()
            if (row is None or receipt is None or len(files) != row["part_count"]
                    or sum(size for _, size, _ in files) > row["body_bytes"]
                    or sum(charge(size) for _, size, _ in files) > receipt["charge"]):
                raise QueueError(409, "Queue intake cannot be committed")
            now = self.now()
            expires = min(now + INPUT_TTL, self.db.execute("SELECT expires FROM owners WHERE id=?", (owner,)).fetchone()[0])
            self.db.execute("INSERT INTO batches VALUES(?,?,?)", (batch, owner, now))
            self.db.execute("DELETE FROM storage_entries WHERE id=?", (op,))
            for ordinal, (name, size, digest) in enumerate(files):
                job = uuid.uuid4().hex
                self.db.execute("INSERT INTO jobs(id,owner,batch,ordinal,name,state,expires) VALUES(?,?,?,?,?,'uploaded',?)",
                                (job, owner, batch, ordinal, name, expires))
                self.db.execute("""INSERT INTO storage_entries(id,owner,operation,job,object_key,kind,bytes,charge,digest)
                    VALUES(?,?,?,?,?,'input',?,?,?)""", (job, owner, op, job, f"{op}/{ordinal}", size, charge(size), digest))
            self.db.execute("UPDATE operations SET status='accepted',batch=? WHERE id=?", (batch, op))
            self.fault("accept_before_commit")
        self.fault("accept_committed")
        return batch

    def view_job(self, row) -> dict:
        dto = {key: row[key] for key in ('id','name','state','expires','edge','output','failure','retry_used')}
        policy = row['policy'] or ''
        dto['accepted_options'] = parse_options(policy.removeprefix(OPTIONS_POLICY)) if policy.startswith(OPTIONS_POLICY) else {}
        dto['cancellation_pending'] = row['cancel_reason'] is not None and row['state'] in ACTIVE
        detected = json.loads(row['detected']) if row['detected'] else None
        if detected and detected.get('status') == 'identified':
            detected['options'] = [public_edge(edge, detected['characteristics']) for edge in
                                   options_for(detected['format'], detected['characteristics'])]
        dto['identification'] = detected
        return dto

    def owned_job(self, owner: str, proof: bytes, job: str):
        self.authorize(owner, proof)
        row = self.db.execute('SELECT * FROM jobs WHERE id=? AND owner=?', (job, owner)).fetchone()
        if row is None:
            raise QueueError(404, 'Queue record unavailable')
        return row

    def job(self, owner: str, proof: bytes, job: str) -> dict:
        return self.view_job(self.owned_job(owner, proof, job))

    def batches(self, owner: str, proof: bytes) -> list:
        self.authorize(owner, proof)
        return [dict(row) for row in self.db.execute("""
            SELECT batches.id,batches.created,count(jobs.id) AS count,
                   (SELECT name FROM jobs WHERE batch=batches.id AND name!='' ORDER BY ordinal LIMIT 1) AS name
            FROM batches
            LEFT JOIN jobs ON jobs.batch=batches.id WHERE batches.owner=?
            GROUP BY batches.id ORDER BY batches.created DESC,batches.id LIMIT 32""", (owner,))]

    def owned_batch(self, owner: str, proof: bytes, batch: str) -> list:
        self.authorize(owner, proof)
        if self.db.execute("SELECT 1 FROM batches WHERE id=? AND owner=?", (batch, owner)).fetchone() is None:
            raise QueueError(404, "Queue record unavailable")
        return self.db.execute("SELECT * FROM jobs WHERE owner=? AND batch=? ORDER BY ordinal",
                               (owner, batch)).fetchall()

    def batch(self, owner: str, proof: bytes, batch: str) -> dict:
        return {"id": batch, "jobs": [self.view_job(row) for row in self.owned_batch(owner, proof, batch)]}

    def preview(self, owner: str, proof: bytes, batch: str) -> dict:
        destinations = {}
        now = self.now()
        rows = self.owned_batch(owner, proof, batch)
        for row in rows:
            if row['state'] != 'ready' or row['expires'] <= now:
                continue
            detected = json.loads(row['detected'])
            for edge in options_for(detected['format'], detected['characteristics']):
                item = destinations.setdefault(edge.destination, {"output": edge.destination, "jobs": {}})
                item["jobs"][row['id']] = public_edge(edge, detected['characteristics'])
        return {"id": batch, "outputs": list(destinations.values())}

    def mutation(self, owner: str, proof: bytes, scope: tuple[str, str, str], key: str) -> dict:
        self.authorize(owner, proof)
        row = self.find_mutation(owner, scope, key)
        if row is None:
            raise QueueError(404, "Queue record unavailable")
        return json.loads(row['receipt'])

    def find_mutation(self, owner: str, scope: tuple[str, str, str], key: str):
        return self.db.execute("""SELECT fingerprint,receipt FROM mutations WHERE owner=? AND method=?
            AND operation=? AND target=? AND key=? AND expires>?""", (owner, *scope, key, self.now())).fetchone()

    def mutate(self, owner: str, proof: bytes, scope: tuple[str, str, str], key: str,
               payload, action, *, releasing: bool = False) -> dict:
        try:
            return self._record_mutation(owner, proof, scope, key, payload, action, releasing=releasing)
        except sqlite3.Error as exc:
            if not releasing or getattr(exc, 'sqlite_errorcode', None) != sqlite3.SQLITE_FULL:
                raise
            # The failed transaction has rolled back. The release can still fit in existing pages.
            with self.transaction():
                return action()

    def _record_mutation(self, owner, proof, scope, key, payload, action, *, releasing):
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        with self.transaction():
            self.authorize(owner, proof)
            row = self.find_mutation(owner, scope, key)
            if row is not None:
                if row['fingerprint'] != fingerprint:
                    raise QueueError(409, 'Idempotency key belongs to a different request')
                return json.loads(row['receipt'])
            if not self.has_control_headroom():
                if releasing:
                    return action()
                raise QueueError(507, 'Queue control storage is at capacity')
            now = self.now()
            total, owned = self.db.execute(
                'SELECT count(*),sum(owner=?) FROM mutations WHERE expires>?', (owner, now)).fetchone()
            if total >= MAX_MUTATIONS or (owned or 0) >= MAX_OWNER_MUTATIONS:
                if releasing:
                    return action()
                raise QueueError(429, 'Queue mutation records are at capacity')
            receipt = action()
            self.db.execute('DELETE FROM mutations WHERE expires<=?', (now,))
            self.db.execute('INSERT INTO mutations VALUES(?,?,?,?,?,?,?,?)',
                            (owner, *scope, key, fingerprint, json.dumps(receipt), now + MUTATION_TTL))
        return receipt

    def schedule_batch(self, owner: str, proof: bytes, batch: str, selections: dict[str, str | dict], key: str) -> dict:
        def apply():
            rows = {row['id']: row for row in self.owned_batch(owner, proof, batch)}
            planned, errors = [], {}
            for job, selection in selections.items():
                try:
                    if job not in rows:
                        raise QueueError(404, 'Job is unavailable in this batch')
                    row = rows[job]
                    edge_id, options = (selection, {}) if isinstance(selection, str) else (selection['edge'], selection['options'])
                    plan = self.schedule_edge(row, edge_id, options=options)
                    if plan is not None:
                        planned.append((row['ordinal'], job, plan))
                except QueueError as exc:
                    errors[job] = str(exc)
            if errors:
                raise QueueError(409, 'Correct the selected jobs before scheduling', jobs=errors)
            for _, job, plan in sorted(planned):
                self.enqueue(job, *plan)
            return {"status": "accepted", "batch": batch, "jobs": [job for job in rows if job in selections]}

        scope = ("POST", "schedule", f"/api/queue/owners/{owner}/batches/{batch}")
        receipt = self.mutate(owner, proof, scope, key, selections, apply)
        self.fault('conversion_scheduled')
        return receipt

    def edge_for(self, row, edge_id: str):
        detected = json.loads(row['detected']) if row['detected'] else {}
        edge = EDGES_BY_ID.get(edge_id)
        if (edge is None or edge.source != detected.get('format')
                or not edge.usable(detected.get('characteristics', {}))):
            raise QueueError(422, 'Conversion edge unavailable for this input')
        return edge

    def validated_options(self, row, edge, options: dict) -> dict:
        detected = json.loads(row['detected']) if row['detected'] else {}
        try:
            return edge.validate_options(options, detected.get('characteristics', {}))
        except ValueError as exc:
            raise QueueError(422, str(exc)) from None

    def policy_options(self, row, edge) -> str:
        policy = row['policy']
        if row['output'] == edge.destination:
            if policy == POLICY:
                return ""
            if policy and policy.startswith(OPTIONS_POLICY):
                raw = policy.removeprefix(OPTIONS_POLICY)
                try:
                    self.validated_options(row, edge, parse_options(raw))
                except ValueError:
                    raise QueueError(422, 'Invalid stored conversion options') from None
                return raw
        raise QueueError(422, 'Conversion policy is no longer available')

    def schedule_edge(self, row, edge_id: str, retry: bool = False, *, options: dict | None = None):
        if retry:
            if (row['expires'] <= self.now() or row['cancel_reason'] is not None
                    or row['state'] != 'interrupted' or row['retry_used'] or not row['edge']):
                raise QueueError(409, 'Queue retry unavailable')
            edge = self.edge_for(row, row['edge'])
            self.policy_options(row, edge)
            return edge, row['policy']
        raw = json.dumps(options, separators=(',', ':'), sort_keys=True) if options else ""
        policy = OPTIONS_POLICY + raw if raw else POLICY
        if row['edge'] == edge_id and row['policy'] == policy:
            # Accepted settings are immutable, including after the worker leaves the queue.
            return None
        if row['expires'] <= self.now() or row['cancel_reason'] is not None:
            raise QueueError(409, 'Queue job is no longer eligible')
        if row['state'] != 'ready':
            raise QueueError(409, 'Queue job is not ready to schedule')
        edge = self.edge_for(row, edge_id)
        self.validated_options(row, edge, options or {})
        return edge, policy

    def enqueue(self, job: str, edge, policy: str, retry: bool = False) -> None:
        queue_order = self.db.execute('UPDATE queue_meta SET enqueue_seq=enqueue_seq+1 WHERE id=1 '
                                      'RETURNING enqueue_seq').fetchone()[0]
        self.db.execute("""UPDATE jobs SET state='queued',edge=?,output=?,policy=?,queued_at=?,queue_order=?,
            retry_used=?,failure=NULL WHERE id=?""",
            (edge.id, edge.destination, policy, self.now(), queue_order, int(retry), job))

    def schedule(self, owner: str, proof: bytes, job: str, edge_id: str,
                 retry: bool = False, key: str | None = None, options: dict | None = None) -> dict:
        def apply():
            row = self.owned_job(owner, proof, job)
            plan = self.schedule_edge(row, edge_id, retry, options=options)
            if plan is not None:
                self.enqueue(job, *plan, retry=retry)
            return {"status": "accepted", "job": job}

        if key is None:
            with self.transaction():
                apply()
            receipt = self.job(owner, proof, job)
        else:
            scope = ("POST", "retry" if retry else "schedule", f"/api/queue/owners/{owner}/jobs/{job}")
            selection = {"edge": edge_id, "options": options} if options else edge_id
            receipt = self.mutate(owner, proof, scope, key, selection, apply)
        self.fault('conversion_scheduled')
        return receipt

    def terminal(self, row, state: str, reason: str | None = None) -> None:
        job = row['id']
        # The existing trigger allows active expiry through the cancellation edge.
        if row['state'] in ACTIVE and state == 'expired':
            self.db.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (job,))
        self.db.execute("""UPDATE jobs SET state=?,name=CASE WHEN ?='expired' THEN '' ELSE name END,
            detected=NULL,failure=?,cancel_reason=NULL,expires=? WHERE id=?""", (state, state, reason, self.now() + TOMBSTONE_TTL, job))
        self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE job=?", (job,))

    def request_cancel(self, row) -> None:
        if row['state'] in ACTIVE:
            self.db.execute("UPDATE jobs SET cancel_reason=coalesce(cancel_reason,'cancelled') WHERE id=?", (row['id'],))
        elif row['state'] in WAITING:
            self.terminal(row, 'cancelled')

    def cancel(self, owner: str, proof: bytes, job: str, key: str | None = None) -> None:
        def apply():
            row = self.owned_job(owner, proof, job)
            if row['state'] not in (*ACTIVE, *WAITING, 'cancelled'):
                raise QueueError(409, 'Queue job is not cancellable')
            self.request_cancel(row)
            return {"status": "accepted", "job": job}

        if key is None:
            with self.transaction():
                apply()
        else:
            scope = ("POST", "cancel", f"/api/queue/owners/{owner}/jobs/{job}")
            self.mutate(owner, proof, scope, key, None, apply, releasing=True)
        self.fault('cancellation_committed')
        self.cleanup()

    def cancel_batch(self, owner: str, proof: bytes, batch: str, key: str) -> dict:
        def apply():
            for row in self.owned_batch(owner, proof, batch):
                self.request_cancel(row)
            return {"status": "accepted", "batch": batch}

        scope = ("POST", "cancel", f"/api/queue/owners/{owner}/batches/{batch}")
        receipt = self.mutate(owner, proof, scope, key, None, apply, releasing=True)
        self.fault('cancellation_committed')
        self.cleanup()
        return receipt

    def delete_result(self, owner: str, proof: bytes, job: str, key: str | None = None) -> None:
        def apply():
            row = self.owned_job(owner, proof, job)
            if row['state'] == 'completed':
                self.terminal(row, 'expired', 'result_deleted')
            elif row['state'] != 'expired':
                raise QueueError(409, 'Queue result is unavailable')
            return {"status": "accepted", "job": job}

        if key is None:
            with self.transaction():
                apply()
        else:
            scope = ("DELETE", "result", f"/api/queue/owners/{owner}/jobs/{job}")
            self.mutate(owner, proof, scope, key, None, apply, releasing=True)
        self.cleanup()

    def revoke(self, owner: str, proof: bytes) -> None:
        with self.transaction():
            self.authorize(owner, proof)
            self.db.execute("UPDATE owners SET revoked=1 WHERE id=?", (owner,))
            self.db.execute("DELETE FROM credentials WHERE owner=?", (owner,))
            for row in self.db.execute("SELECT * FROM jobs WHERE owner=?", (owner,)).fetchall():
                if row['state'] in ACTIVE:
                    self.db.execute("UPDATE jobs SET cancel_reason='cancelled' WHERE id=?", (row['id'],))
                elif row['state'] in WAITING or row['state'] == 'completed':
                    self.terminal(row, 'expired' if row['state'] == 'completed' else 'cancelled')
        for pin in self.pins.values():
            if pin['owner'] == owner:
                pin['revoked'].set()
        self.cleanup()

    def abort(self, op: str) -> None:
        with self.transaction():
            changed = self.db.execute("UPDATE operations SET status='failed' WHERE id=? AND status='receiving'",
                                      (op,)).rowcount
            if changed:
                self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE id=?", (op,))
        if changed:
            self.cleanup()

    def _remove_group(self, root: Path, operation: str, only: str | None = None) -> None:
        if not _identifier(operation):
            raise RuntimeError("Invalid queue object key")
        path = root / operation
        try:
            info = path.lstat()
        except FileNotFoundError:
            sync_directory(root)
            return
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_dev != root.stat().st_dev:
            raise RuntimeError("Invalid queue object group")
        for item in path.iterdir():
            if not item.name.isascii() or not item.name.isdecimal() or not stat.S_ISREG(item.lstat().st_mode):
                raise RuntimeError("Unexpected queue object")
            if only is None or item.name == only:
                item.unlink()
        sync_directory(path)
        if not any(path.iterdir()):
            path.rmdir()
            sync_directory(root)

    def cleanup(self) -> None:
        rows = self.db.execute("SELECT * FROM storage_entries WHERE cleanup=1").fetchall()
        pinned = {pin['id'] for pin in self.pins.values()}
        for row in rows:
            if row['id'] in pinned:
                continue
            self.fault("cleanup_intent")
            if row["kind"] == "incoming":
                self._remove_group(self.mounts.data / "incoming", row["operation"])
                self._remove_group(self.mounts.data / "objects", row["operation"])
            elif row["kind"] == "input":
                op, name = row["object_key"].split("/")
                self._remove_group(self.mounts.data / "objects", op, name)
            elif row["kind"] in {"publication", "result"}:
                name = row["object_key"]
                if not _identifier(name):
                    raise RuntimeError("Unsafe publication key")
                destination = self.mounts.data / "results"
                for suffix in ("", ".partial"):
                    (destination / (name + suffix)).unlink(missing_ok=True)
                sync_directory(destination)
            elif row["kind"] == "workspace":
                path = self.mounts.workspace / row["object_key"]
                if not _identifier(path.name) or path.parent != self.mounts.workspace:
                    raise RuntimeError("Unsafe workspace key")
                if path.is_mount():
                    raise RuntimeError("Unexpected nested workspace mount")
                if path.exists() or path.is_symlink():
                    shutil.rmtree(path)
                sync_directory(self.mounts.workspace)
            else:
                raise RuntimeError("Unsupported queue cleanup liability")
            self.fault("file_deleted")
            with self.transaction():
                self.db.execute("DELETE FROM storage_entries WHERE id=? AND cleanup=1", (row["id"],))
            self.fault("accounting_released")

    def reserve_attempt(self, row, generation: str, kind: str, workspace_bytes: int, output_bytes: int):
        if self.db.execute("SELECT 1 FROM storage_entries WHERE kind='workspace'").fetchone() is not None:
            raise QueueError(429, 'The isolated workspace is reserved')
        owner, job, edge = row['owner'], row['id'], row['edge'] if kind == 'convert' else None
        capacity, _ = fs_bytes(self.mounts.data)
        unwritten = self.unwritten_data()
        _, free = fs_bytes(self.mounts.data)
        budget = min(self.mounts.data_limit, capacity) * 9 // 10
        _, workspace_free = fs_bytes(self.mounts.workspace)
        pledged = charge(output_bytes) if output_bytes else 0
        if (workspace_bytes > workspace_free or (pledged and
                (pledged + unwritten > free or self._usage(None)[0] + pledged > budget
                or self._usage(owner)[0] + pledged > budget * 3 // 4
                or os.statvfs(self.mounts.data).f_favail < 2))):
            raise QueueError(507, 'Execution storage is at capacity')
        workspace = (generation, owner, job, generation, 'workspace', workspace_bytes, workspace_bytes,
                     generation, self.lifetime.epoch, edge)
        rows = [workspace]
        output_key = None
        if pledged:
            output_key = uuid.uuid4().hex
            rows.append((output_key, owner, job, output_key, 'publication', output_bytes, pledged,
                         generation, self.lifetime.epoch, edge))
        self.db.executemany("""INSERT INTO storage_entries(id,owner,job,object_key,kind,bytes,charge,generation,epoch,edge)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", rows)
        return self.mounts.workspace / generation, output_key

    def reserve_execution_storage(self, job: str, generation: str, workspace_bytes: int, output_bytes: int):
        """Manual claim used by the disposable storage qualification."""
        with self.transaction():
            row = self.live_claim(job, generation)
            if row['kind'] != 'convert' or self.stop_reason(row):
                raise QueueError(409, 'Queue attempt is not current')
            return self.reserve_attempt(row, generation, 'convert', workspace_bytes, output_bytes)

    def claim(self) -> dict | None:
        claimed = None
        with self.transaction():
            if self.db.execute("SELECT 1 FROM storage_entries WHERE kind='workspace'").fetchone():
                return None
            now = self.now()
            first = self.db.execute('SELECT stage FROM queue_meta WHERE id=1').fetchone()[0]
            order = ('probe', 'convert') if first == 'probe' else ('convert', 'probe')
            for kind in order:
                ready = 'uploaded' if kind == 'probe' else 'queued'
                active = 'identifying' if kind == 'probe' else 'running'
                rows = self.db.execute("""SELECT jobs.*,storage_entries.object_key,storage_entries.bytes,
                    storage_entries.digest FROM jobs JOIN owners ON owners.id=jobs.owner
                    JOIN batches ON batches.id=jobs.batch
                    JOIN storage_entries ON storage_entries.job=jobs.id AND storage_entries.kind='input'
                    WHERE jobs.state=? AND jobs.expires>? AND owners.expires>? AND owners.revoked=0
                    AND jobs.cancel_reason IS NULL AND storage_entries.cleanup=0
                    ORDER BY owners.dispatched,coalesce(jobs.queue_order,batches.rowid),batches.rowid,jobs.ordinal""",
                    (ready, now, now)).fetchall()
                blocked_owners = set()
                for row in rows:
                    if kind == 'convert':
                        try:
                            edge = self.edge_for(row, row['edge'])
                            raw_options = self.policy_options(row, edge)
                        except QueueError:
                            self.terminal(row, 'failed', 'capability_changed')
                            continue
                    else:
                        edge, raw_options = None, ''
                    # Each job in this stage has the same pledge. An owner's next job
                    # cannot fit until charges are released or another owner is considered.
                    if row['owner'] in blocked_owners:
                        continue
                    generation = uuid.uuid4().hex
                    try:
                        workspace, output = self.reserve_attempt(row, generation, kind,
                                                                  3 * self.result_limit if edge else MIB,
                                                                  self.result_limit if edge else 0)
                    except QueueError as exc:
                        if exc.status == 507:
                            blocked_owners.add(row['owner'])
                            continue
                        raise
                    number = self.db.execute('SELECT coalesce(max(number),0)+1 FROM attempts WHERE job=?',
                                             (row['id'],)).fetchone()[0]
                    if number > 4:
                        raise RuntimeError('Queue attempt limit exceeded')
                    limit = config.CONVERSION_TIMEOUT_SECONDS
                    if kind == 'probe':
                        limit = min(limit, config.IDENTIFICATION_TIMEOUT_SECONDS)
                    timeout = min(limit, row['expires'] - now)
                    self.db.execute("""INSERT INTO attempts(job,number,generation,epoch,kind,lease_until,ended,edge)
                        VALUES(?,?,?,?,?,?,NULL,?)""", (row['id'], number,generation,self.lifetime.epoch,kind,
                                                        now + timeout,edge.id if edge else None))
                    self.db.execute("UPDATE jobs SET state=? WHERE id=?", (active, row['id']))
                    self.db.execute("UPDATE owners SET dispatched=(SELECT coalesce(max(dispatched),0)+1 FROM owners) "
                                    "WHERE id=?", (row['owner'],))
                    self.db.execute("UPDATE queue_meta SET stage=? WHERE id=1", ('convert' if kind == 'probe' else 'probe',))
                    claimed = dict(row) | {'generation': generation, 'kind': kind, 'workspace': workspace,
                                           'publication': output, 'timeout': timeout, 'selected': edge,
                                           'raw_options': raw_options}
                    break
                if claimed is not None:
                    break
        if claimed is not None:
            self.fault('execution_claimed')
        return claimed

    def live_claim(self, job: str, generation: str):
        row = self.db.execute("""SELECT jobs.*,attempts.kind,attempts.lease_until,attempts.edge AS attempt_edge,
            owners.revoked,owners.expires AS owner_expires FROM jobs
            JOIN attempts ON jobs.id=attempts.job JOIN owners ON owners.id=jobs.owner
            WHERE jobs.id=? AND attempts.generation=? AND attempts.epoch=? AND attempts.ended IS NULL""",
                              (job, generation, self.lifetime.epoch)).fetchone()
        if (row is None or row['state'] != ('identifying' if row['kind'] == 'probe' else 'running')
                or row['attempt_edge'] != row['edge']):
            raise QueueError(409, 'Queue attempt is no longer authorized')
        return row

    def stop_reason(self, row, *, check_lease: bool = True) -> str | None:
        now = self.now()
        if row['cancel_reason'] == 'cancelled' or row['revoked']:
            return 'cancelled'
        if row['cancel_reason'] == 'expired' or min(row['expires'], row['owner_expires']) <= now:
            return 'expired'
        if check_lease and row['lease_until'] <= now:
            return 'timeout'
        return None

    def check_claim(self, job: str, generation: str) -> str | None:
        return self.stop_reason(self.live_claim(job, generation), check_lease=False)

    def publication_target(self, job: str, output_key: str, generation: str):
        if output_key in self.copy_claims:
            raise QueueError(409, 'Result copy is already in progress')
        claim = self.live_claim(job, generation)
        self.require_publishable(claim)
        row = self.db.execute("""SELECT bytes FROM storage_entries WHERE id=? AND job=? AND owner=? AND
            generation=? AND epoch=? AND edge IS ? AND kind='publication' AND cleanup=0""",
            (output_key, job, claim['owner'], generation, self.lifetime.epoch, claim['edge'])).fetchone()
        if row is None:
            raise QueueError(409, 'Output reservation unavailable')
        self.copy_claims.add(output_key)
        return self.mounts.data / 'results' / output_key, row['bytes']

    def release_copy_claim(self, key: str) -> None:
        self.copy_claims.discard(key)

    def require_publishable(self, row) -> None:
        if row['kind'] != 'convert' or self.stop_reason(row) is not None:
            raise QueueError(409, 'Conversion is no longer authorized')
        if row['edge'] is not None:
            edge = self.edge_for(row, row['edge'])
            self.policy_options(row, edge)

    def commit_publication(self, job: str, key: str, finished, size: int, digest: str):
        with finished.publication(finished.generation), self.transaction():
            row = self.live_claim(job, finished.generation)
            self.require_publishable(row)
            if key not in self.copy_claims:
                raise QueueError(409, 'Result copy has no authorized claimant')
            reserved = self.db.execute("""UPDATE storage_entries SET kind='result',bytes=?,charge=?,digest=?
                WHERE id=? AND job=? AND owner=? AND generation=? AND epoch=? AND edge IS ?
                AND kind='publication' AND bytes>=? AND cleanup=0""",
                (size, charge(size), digest, key, job, row['owner'], finished.generation,
                 self.lifetime.epoch, row['edge'], size)).rowcount
            if reserved != 1:
                raise QueueError(409, 'Output publication is no longer authorized')
            self.end_attempt(job, finished.generation)
            self.db.execute("""UPDATE jobs SET state='completed',expires=MIN(?,?)
                WHERE id=?""", (self.now() + RESULT_TTL, row['owner_expires'], job))
            self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE job=? AND kind='input'", (job,))
            self.fault('publication_before_commit')
            self.require_publishable(row)
        self.fault('publication_committed')
        self.cleanup()

    def end_attempt(self, job: str, generation: str) -> None:
        self.db.execute('UPDATE attempts SET ended=? WHERE job=? AND generation=? AND epoch=? AND ended IS NULL',
                        (self.now(), job, generation, self.lifetime.epoch))
        self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE job=? AND generation=? AND epoch=? "
                        "AND kind IN ('workspace','publication')", (job, generation, self.lifetime.epoch))

    def settle(self, job: str, generation: str, *, detected=None, failure=None, interrupted=False) -> None:
        with self.transaction():
            row = self.live_claim(job, generation)
            reason = self.stop_reason(row, check_lease=not interrupted)
            self.end_attempt(job, generation)
            if reason in ('cancelled','expired'):
                self.terminal(row, reason)
            elif reason == 'timeout' or failure is not None:
                self.terminal(row, 'failed', reason or failure)
            elif interrupted:
                self.interrupt(row)
            else:
                self.record_identification(row, detected)
            self.fault('attempt_before_commit')
        self.fault('attempt_committed')
        self.cleanup()

    def interrupt(self, row) -> None:
        job = row['id']
        self.db.execute("UPDATE jobs SET state='interrupted',failure='interrupted' WHERE id=?", (job,))
        if row['kind'] == 'probe':
            count = self.db.execute("SELECT count(*) FROM attempts WHERE job=? AND kind='probe'", (job,)).fetchone()[0]
            if count == 1:
                self.db.execute("UPDATE jobs SET state='uploaded' WHERE id=?", (job,))
            else:
                self.terminal(dict(row) | {'state':'interrupted'}, 'cancelled', 'probe_retry_exhausted')
        elif row['retry_used']:
            self.terminal(dict(row) | {'state':'interrupted'}, 'cancelled', 'conversion_retry_exhausted')

    def record_identification(self, row, detected) -> None:
        options = options_for(detected['format'], detected['characteristics']) if detected['status'] == 'identified' else []
        if not options:
            self.terminal(row, 'failed', detected['status'] if detected['status'] != 'identified' else 'no_direct_edge')
            return
        _, compound = split_compound_suffix(row['name'])
        _, dot, suffix = row['name'].rpartition('.')
        extension = compound or (suffix.lower() if dot else '')
        warning = 'Filename extension differs from detected content' if extension and name_hint(extension) != detected['format'] else None
        payload = detected | {'warning': warning}
        self.db.execute("UPDATE jobs SET state='ready',detected=?,failure=NULL WHERE id=?",
                        (json.dumps(payload, separators=(',', ':')), row['id']))

    def acquire_pin(self, owner: str, proof: bytes, job: str) -> dict:
        row = self.owned_job(owner, proof, job)
        if (row['state'] == 'completed' and row['expires'] <= self.now()
                or row['state'] == 'expired' and row['failure'] == 'result_expired'):
            raise QueueError(410, 'Retained result has expired')
        if row['state'] != 'completed' or row['output'] is None:
            raise QueueError(404, 'Completed result unavailable')
        if len(self.pins) >= 4 or sum(pin['owner'] == owner for pin in self.pins.values()) >= 2:
            raise QueueError(429, 'Download slots are busy')
        result = self.db.execute("""SELECT * FROM storage_entries WHERE job=? AND owner=? AND kind='result'
            AND cleanup=0""", (job, owner)).fetchone()
        if result is None or not _identifier(result['object_key']):
            raise QueueError(404, 'Completed result unavailable')
        pin = dict(result) | {'token': uuid.uuid4().hex, 'revoked': Event(), 'name': row['name'],
                             'output': row['output']}
        self.pins[pin['token']] = pin
        self.fault('download_pin_acquired')
        return pin

    def authorize_pin(self, owner: str, proof: bytes, job: str, token: str) -> float:
        row = self.owned_job(owner, proof, job)
        pin = self.pins.get(token)
        if (pin is None or pin['job'] != job or pin['owner'] != owner or pin['revoked'].is_set()
                or row['state'] != 'completed' or row['expires'] <= self.now()):
            raise QueueError(404, 'Completed result unavailable')
        return min(1800, row['expires'] - self.now())

    def release_pin(self, token: str) -> None:
        self.pins.pop(token, None)
        self.fault('download_pin_released')
        if not self.lifetime.shutdown_requested:
            self.cleanup()

    def sweep(self) -> None:
        now = self.now()
        with self.transaction():
            for row in self.db.execute("""SELECT jobs.* FROM jobs JOIN owners ON owners.id=jobs.owner
                WHERE (jobs.expires<=? OR owners.expires<=?)""", (now, now)).fetchall():
                if row['state'] in ACTIVE:
                    self.db.execute("UPDATE jobs SET cancel_reason=coalesce(cancel_reason,'expired') WHERE id=?", (row['id'],))
                elif row['state'] == 'completed':
                    self.terminal(row, 'expired', 'result_expired')
                elif row['state'] in WAITING:
                    self.terminal(row, 'expired')
            self.db.execute("DELETE FROM jobs WHERE state IN ('failed','cancelled','expired') AND expires<=? "
                            "AND id NOT IN (SELECT job FROM storage_entries WHERE job IS NOT NULL)", (now,))
            self.db.execute("DELETE FROM operations WHERE expires<=? AND status!='receiving' AND id NOT IN "
                            "(SELECT operation FROM storage_entries WHERE operation IS NOT NULL)", (now,))
            self.db.execute("DELETE FROM batches WHERE id NOT IN (SELECT batch FROM jobs) "
                            "AND id NOT IN (SELECT batch FROM operations WHERE batch IS NOT NULL)")
            self.db.execute("DELETE FROM mutations WHERE expires<=?", (now,))
            self.db.execute("DELETE FROM owners WHERE (expires<=? OR revoked=1) AND id NOT IN (SELECT owner FROM operations) "
                            "AND id NOT IN (SELECT owner FROM batches)", (now,))
        self.cleanup()

    def reconcile(self) -> None:
        # This runs only after the lifetime gate has authorized the previous teardown.
        with self.transaction():
            active = self.db.execute("""SELECT jobs.*,attempts.kind,attempts.lease_until,
                owners.revoked,owners.expires AS owner_expires FROM jobs JOIN attempts ON jobs.id=attempts.job
                JOIN owners ON owners.id=jobs.owner WHERE attempts.ended IS NULL""").fetchall()
            for row in active:
                reason = self.stop_reason(row, check_lease=False)
                if reason is not None:
                    self.terminal(row, reason)
                else:
                    self.interrupt(row)
            self.db.execute("UPDATE attempts SET ended=? WHERE ended IS NULL", (self.now(),))
            self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE kind IN ('publication','workspace')")
        for row in self.db.execute("SELECT id FROM operations WHERE status='receiving'").fetchall():
            self.abort(row["id"])
        self.cleanup()
        if self.db.execute("""SELECT 1 FROM jobs WHERE
            (state IN ('uploaded','identifying','ready','queued','running','interrupted') AND
             (SELECT count(*) FROM storage_entries WHERE job=jobs.id AND kind='input')!=1)
            OR (state='completed' AND
             (SELECT count(*) FROM storage_entries WHERE job=jobs.id AND kind='result')!=1) LIMIT 1""").fetchone():
            raise RuntimeError("Missing retained object reservation")
        rows = self.db.execute("SELECT * FROM storage_entries WHERE kind!='quarantine'").fetchall()
        keys = set()
        results = set()
        for row in rows:
            if row["kind"] == "result" and _identifier(row["object_key"]):
                verify_input(self.mounts.data / "results" / row["object_key"], row["bytes"], row["digest"])
                results.add(row["object_key"])
                continue
            op, sep, name = (row["object_key"] or "").partition("/")
            if row["kind"] != "input" or not sep or not _identifier(op) or not name.isascii() or not name.isdecimal():
                raise RuntimeError("Unrecognized retained storage liability")
            group = self.mounts.data / "objects" / op
            info = group.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise RuntimeError("Unsafe retained object group")
            verify_input(group / name, row["bytes"], row["digest"])
            keys.add((op, name))
        objects = self.mounts.data / "objects"
        for group in objects.iterdir():
            if not stat.S_ISDIR(group.lstat().st_mode) or not any(op == group.name for op, _ in keys):
                self.quarantine_storage()
            for item in group.iterdir():
                if (group.name, item.name) not in keys:
                    self.quarantine_storage()
        if ({item.name for item in (self.mounts.data / "results").iterdir()} != results
                or any((self.mounts.data / "incoming").iterdir())
                or any((self.mounts.data / "quarantine").iterdir())
                or any(item.name != ".queue-store" for item in self.mounts.workspace.iterdir())
                or {item.name for item in self.mounts.data.iterdir()} != {".queue-store", "incoming", "objects",
                                                                        "results", "quarantine"}):
            self.quarantine_storage()
        with self.transaction():
            self.db.execute("DELETE FROM storage_entries WHERE kind='quarantine'")

    def quarantine_storage(self):
        # Unknown contents stay in place. Reserve the entire data budget until reviewed.
        with self.transaction():
            self.db.execute("""INSERT OR IGNORE INTO storage_entries(id,kind,bytes,charge)
                VALUES('quarantine','quarantine',0,?)""", (self.mounts.data_limit,))
        raise RuntimeError("Unaccounted queue storage; operator inspection required")


def sqlite_error(exc: sqlite3.Error) -> QueueError:
    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
        return QueueError(507, "Queue control storage is full")
    return QueueError(503, "Queue metadata unavailable")
