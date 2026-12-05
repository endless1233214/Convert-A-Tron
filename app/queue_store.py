"""Serialized durable intake metadata and reconciliation for the queue checkpoint."""
from __future__ import annotations

import asyncio
import errno
import hashlib
import hmac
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

from .queue_storage import DB_PAGES, MIB, PAGE_SIZE, QueueMounts, fs_bytes, sync_directory, verify_input
from .recovery_fence import Lifetime, _identifier

APPLICATION_ID = 0x43415451
SCHEMA_VERSION = 1
MAX_OWNERS = 64
MAX_OPERATIONS = 256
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
CREATE TRIGGER job_transition BEFORE UPDATE OF state ON jobs
WHEN NEW.state IS NOT OLD.state AND NOT (
    (OLD.state='uploaded' AND NEW.state IN ('identifying','cancelled','expired')) OR
    (OLD.state='identifying' AND NEW.state IN ('ready','failed','cancelled','interrupted')) OR
    (OLD.state='ready' AND NEW.state IN ('queued','cancelled','expired')) OR
    (OLD.state='queued' AND NEW.state IN ('running','cancelled','expired')) OR
    (OLD.state='running' AND NEW.state IN ('completed','failed','cancelled','interrupted')) OR
    (OLD.state='interrupted' AND NEW.state IN ('uploaded','queued','cancelled','expired')) OR
    (OLD.state='completed' AND NEW.state IN ('failed','expired')) OR
    (OLD.state IN ('failed','cancelled') AND NEW.state='expired'))
BEGIN SELECT RAISE(ABORT,'invalid job transition'); END;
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


class QueueError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def proof_digest(owner: str, proof: str) -> bytes:
    return hashlib.sha256(f"convert-a-tron/queue/browser/v1\0{owner}\0{proof}".encode("ascii")).digest()


def charge(size: int) -> int:
    # One filesystem block for metadata plus rounded allocated file data.
    return ((size + PAGE_SIZE - 1) // PAGE_SIZE + 1) * PAGE_SIZE


class QueueStore:
    def __init__(self, mounts: QueueMounts, *, fault=None, clock=time.time):
        self.mounts = mounts
        self.clock = clock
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
                    self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    self.db.execute("INSERT INTO queue_meta VALUES(1,?,?,?)", (identity, self.lifetime.epoch, self.now()))
                    self.fault("schema_before_commit")
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                    raise
                sync_directory(self.mounts.control)
            if (self.db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                    or self.db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION
                    or self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
                    or self.db.execute("PRAGMA foreign_key_check").fetchone() is not None):
                raise RuntimeError("Unsupported or inconsistent queue schema")
            row = self.db.execute("SELECT * FROM queue_meta WHERE id=1").fetchone()
            if row is None or row["store"] != identity or row["last_time"] > self.now() + 5:
                raise RuntimeError("Queue identity or clock is inconsistent")
            with self.transaction():
                self.db.execute("UPDATE queue_meta SET epoch=? WHERE id=1", (self.lifetime.epoch,))
            self.reconcile()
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

    def now(self) -> int:
        return int(self.clock())

    @contextmanager
    def transaction(self):
        self.lifetime.require_active()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("UPDATE queue_meta SET last_time=MAX(last_time,?) WHERE id=1", (self.now(),))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def authorize(self, owner: str, proof: bytes) -> None:
        row = self.db.execute("""SELECT digest FROM credentials JOIN owners ON owners.id=owner
            WHERE owner=? AND expires>? AND revoked=0""", (owner, self.now())).fetchone()
        if row is None or not hmac.compare_digest(row["digest"], proof):
            raise QueueError(404, "Queue record unavailable")

    def control_headroom(self) -> None:
        state = os.statvfs(self.mounts.control)
        if state.f_bavail * state.f_frsize < 2 * DB_PAGES * PAGE_SIZE + 4 * MIB or state.f_favail < 16:
            raise QueueError(507, "Queue control storage is at capacity")

    def create_owner(self) -> tuple[str, str, int]:
        self.control_headroom()
        owner, proof, expires = uuid.uuid4().hex, secrets.token_urlsafe(32), self.now() + SESSION_TTL
        with self.transaction():
            if self.db.execute("SELECT count(*) FROM owners").fetchone()[0] >= MAX_OWNERS:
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
            if (jobs + provisional + count > MAX_JOBS or owned + owner_provisional + count > MAX_OWNER_JOBS
                    or reservations >= MAX_INTAKES or owner_reservations >= MAX_OWNER_INTAKES
                    or self.db.execute("SELECT count(*) FROM operations").fetchone()[0] >= MAX_OPERATIONS):
                raise QueueError(429, "Queue intake is at capacity")
            reserved = charge(limit) + count * PAGE_SIZE * 2
            capacity, free = fs_bytes(self.mounts.data)
            budget = min(self.mounts.data_limit, capacity) * 9 // 10
            inodes = os.statvfs(self.mounts.data).f_favail
            if (used + reserved > budget or owner_bytes + reserved > budget * 3 // 4 or reserved > free
                    or inodes < count + 16):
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
                self.db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,'uploaded',?)",
                                (job, owner, batch, ordinal, name, expires))
                self.db.execute("""INSERT INTO storage_entries(id,owner,operation,job,object_key,kind,bytes,charge,digest)
                    VALUES(?,?,?,?,?,'input',?,?,?)""", (job, owner, op, job, f"{op}/{ordinal}", size, charge(size), digest))
            self.db.execute("UPDATE operations SET status='accepted',batch=? WHERE id=?", (batch, op))
            self.fault("accept_before_commit")
        self.fault("accept_committed")
        return batch

    def batch(self, owner: str, proof: bytes, batch: str) -> dict:
        self.authorize(owner, proof)
        if self.db.execute("SELECT 1 FROM batches WHERE id=? AND owner=?", (batch, owner)).fetchone() is None:
            raise QueueError(404, "Queue record unavailable")
        jobs = self.db.execute("SELECT id,name,state,expires FROM jobs WHERE owner=? AND batch=? ORDER BY ordinal",
                               (owner, batch)).fetchall()
        return {"id": batch, "jobs": [dict(row) for row in jobs]}

    def cancel(self, owner: str, proof: bytes, job: str) -> None:
        with self.transaction():
            self.authorize(owner, proof)
            row = self.db.execute("SELECT state FROM jobs WHERE id=? AND owner=?", (job, owner)).fetchone()
            if row is None:
                raise QueueError(404, "Queue record unavailable")
            if row["state"] == "cancelled":
                return
            if row["state"] != "uploaded":
                raise QueueError(409, "Queue job is not cancellable")
            self.db.execute("UPDATE jobs SET state='cancelled',name='',expires=? WHERE id=?",
                            (self.now() + TOMBSTONE_TTL, job))
            self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE job=?", (job,))
        self.cleanup()

    def revoke(self, owner: str, proof: bytes) -> None:
        with self.transaction():
            self.authorize(owner, proof)
            self.db.execute("UPDATE owners SET revoked=1 WHERE id=?", (owner,))
            self.db.execute("DELETE FROM credentials WHERE owner=?", (owner,))
            self.db.execute("""UPDATE jobs SET state=CASE state WHEN 'completed' THEN 'expired' ELSE 'cancelled' END,
                name='',expires=? WHERE owner=? AND state IN ('uploaded','completed')""",
                            (self.now() + TOMBSTONE_TTL, owner))
            self.db.execute("""UPDATE storage_entries SET cleanup=1 WHERE job IN
                (SELECT id FROM jobs WHERE owner=? AND state IN ('cancelled','expired'))""", (owner,))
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
        for row in rows:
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

    def reserve_execution_storage(self, job: str, generation: str, workspace_bytes: int, output_bytes: int):
        """Reserve a single hard-capped workspace and destination for a previously claimed attempt."""
        if not _identifier(generation) or min(workspace_bytes, output_bytes) <= 0:
            raise ValueError("Invalid workspace reservation")
        with self.transaction():
            row = self.db.execute("""SELECT owner FROM jobs JOIN attempts ON jobs.id=attempts.job
                WHERE jobs.id=? AND generation=? AND epoch=? AND ended IS NULL AND state='running'""",
                                  (job, generation, self.lifetime.epoch)).fetchone()
            if row is None:
                raise QueueError(409, "Queue attempt is not current")
            if self.db.execute("SELECT 1 FROM storage_entries WHERE kind='workspace'").fetchone() is not None:
                raise QueueError(429, "The isolated workspace is reserved")
            owner = row["owner"]
            capacity, free = fs_bytes(self.mounts.data)
            budget = min(self.mounts.data_limit, capacity) * 9 // 10
            _, workspace_free = fs_bytes(self.mounts.workspace)
            pledged = charge(output_bytes)
            if (workspace_bytes > workspace_free or pledged > free or self._usage(None)[0] + pledged > budget
                    or self._usage(owner)[0] + pledged > budget * 3 // 4):
                raise QueueError(507, "Execution storage is at capacity")
            output_key = uuid.uuid4().hex
            self.db.executemany("""INSERT INTO storage_entries(id,owner,job,object_key,kind,bytes,charge)
                VALUES(?,?,?,?,?,?,?)""", (
                (generation, owner, job, generation, "workspace", workspace_bytes, workspace_bytes),
                (output_key, owner, job, output_key, "publication", output_bytes, pledged),
            ))
        return self.mounts.workspace / generation, output_key

    def publication_target(self, job: str, output_key: str):
        if output_key in self.copy_claims:
            raise QueueError(409, "Result copy is already in progress")
        row = self.db.execute("SELECT bytes FROM storage_entries WHERE id=? AND job=? AND kind='publication'",
                              (output_key, job)).fetchone()
        if row is None:
            raise QueueError(409, "Output reservation unavailable")
        self.copy_claims.add(output_key)
        return self.mounts.data / "results" / output_key, row["bytes"]

    def release_copy_claim(self, key: str) -> None:
        self.copy_claims.discard(key)

    def commit_publication(self, job: str, key: str, finished, size: int, digest: str):
        # The short visibility transaction rechecks the supervisor latch and the DB claim together.
        with finished.publication(finished.generation), self.transaction():
            if key not in self.copy_claims:
                raise QueueError(409, "Result copy has no authorized claimant")
            changed = self.db.execute("""UPDATE attempts SET ended=? WHERE job=? AND generation=? AND epoch=?
                AND ended IS NULL""", (self.now(), job, finished.generation, self.lifetime.epoch)).rowcount
            reserved = self.db.execute("""UPDATE storage_entries SET kind='result',bytes=?,charge=?,digest=?
                WHERE id=? AND job=? AND kind='publication' AND bytes>=?""",
                                       (size, charge(size), digest, key, job, size)).rowcount
            if changed != 1 or reserved != 1:
                raise QueueError(409, "Output publication is no longer authorized")
            if self.db.execute("""UPDATE jobs SET state='completed',expires=MIN(?,
                (SELECT expires FROM owners WHERE owners.id=jobs.owner)) WHERE id=? AND state='running'""",
                               (self.now() + OPERATION_TTL, job)).rowcount != 1:
                raise QueueError(409, "Queue job is no longer running")
            self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE id=? AND kind='workspace'", (finished.generation,))
        self.cleanup()

    def abandon_publication(self, job: str, key: str, finished):
        with finished.publication(finished.generation), self.transaction():
            present = self.db.execute("SELECT 1 FROM storage_entries WHERE id=? AND job=? AND kind='publication'",
                                      (key, job)).fetchone()
            if present is None:
                return
            if self.db.execute("""UPDATE attempts SET ended=? WHERE job=? AND generation=? AND epoch=?
                AND ended IS NULL""", (self.now(), job, finished.generation, self.lifetime.epoch)).rowcount != 1:
                raise QueueError(409, "Output attempt is no longer authorized")
            self.db.execute("UPDATE jobs SET state='failed',name='',expires=? WHERE id=? AND state='running'",
                            (self.now() + TOMBSTONE_TTL, job))
            self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE id IN (?,?) OR (job=? AND kind='input')",
                            (key, finished.generation, job))
        self.cleanup()

    def sweep(self) -> None:
        now = self.now()
        with self.transaction():
            self.db.execute("UPDATE jobs SET state='expired',name='',expires=? WHERE expires<=? AND state IN ('uploaded','completed')",
                            (now + TOMBSTONE_TTL, now))
            self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE job IN (SELECT id FROM jobs WHERE state='expired')")
            self.db.execute("DELETE FROM jobs WHERE state IN ('failed','cancelled','expired') AND expires<=? "
                            "AND id NOT IN (SELECT job FROM storage_entries WHERE job IS NOT NULL)", (now,))
            self.db.execute("DELETE FROM operations WHERE expires<=? AND status!='receiving' AND id NOT IN "
                            "(SELECT operation FROM storage_entries WHERE operation IS NOT NULL)", (now,))
            self.db.execute("DELETE FROM batches WHERE id NOT IN (SELECT batch FROM jobs) "
                            "AND id NOT IN (SELECT batch FROM operations WHERE batch IS NOT NULL)")
            self.db.execute("DELETE FROM owners WHERE expires<=? AND id NOT IN (SELECT owner FROM operations) "
                            "AND id NOT IN (SELECT owner FROM batches)", (now,))
        self.cleanup()

    def reconcile(self) -> None:
        # This runs only after the lifetime gate has authorized the previous teardown.
        with self.transaction():
            self.db.execute("UPDATE jobs SET state='interrupted' WHERE state='running'")
            self.db.execute("UPDATE jobs SET state='interrupted' WHERE state='identifying'")
            self.db.execute("UPDATE attempts SET ended=? WHERE ended IS NULL", (self.now(),))
            self.db.execute("UPDATE storage_entries SET cleanup=1 WHERE kind IN ('publication','workspace')")
        for row in self.db.execute("SELECT id FROM operations WHERE status='receiving'").fetchall():
            self.abort(row["id"])
        self.cleanup()
        if self.db.execute("""SELECT 1 FROM jobs WHERE
            (state IN ('uploaded','identifying','ready','queued','running','completed','interrupted') AND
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
