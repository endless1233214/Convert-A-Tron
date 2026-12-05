"""Container-side test driver for durable intake with deterministic fail points."""
from __future__ import annotations

import asyncio
import hashlib
import json
import io
import errno
import os
import sqlite3
import subprocess
import sys
import uuid
from dataclasses import replace
from pathlib import Path

from app.main import app
from app.queue_api import QueueOrigin, configure_transport, open_parts, seal_parts
from app.queue_storage import DB_PAGES, QueueMounts, sync_directory, sync_json
from app.queue_publication import copy_candidate
from app.queue_store import QueueError, QueueStore, proof_digest
from app.supervision import Attempt, Outcome, require_container_foreground

ORIGIN = "https://queue.example.test:9443"
PREFIX = "/api/queue"
MUTATE = {"origin": ORIGIN, "x-queue-request": "1"}
DATA = QueueMounts.configured(os.environ["QUEUE_MODE"])


def credentials(store):
    owner, raw, _ = store.create_owner()
    return owner, proof_digest(owner, raw)


def scope(owner):
    return f"{PREFIX}/owners/{owner}/batches"


def key():
    return uuid.uuid4().hex


def approve():
    state = json.loads((DATA.control / "lifetime.json").read_bytes())
    path = DATA.control / "recover.json"
    path.unlink(missing_ok=True)
    record = {"store": state["store"], "dirty": state["dirty"], "nonce": key()}
    sync_json(path, record)
    return record


def require_refused(**kwargs):
    store = QueueStore(DATA)
    try:
        store.open(**kwargs)
    except (OSError, RuntimeError, sqlite3.Error):
        return
    store.close()
    raise AssertionError("Unsafe store opened")


def crash(point, mode="upload"):
    def injected(stage):
        if stage == point:
            os._exit(93)
    store = QueueStore(DATA, fault=injected)
    store.open(initialize=mode == "init", recovery=mode == "recover")
    if mode != "upload":
        raise AssertionError("Expected an initialization failpoint")
    owner, proof = credentials(store)
    operation_key = key()
    print(json.dumps({"owner": owner, "proof": proof.hex(), "key": operation_key}), flush=True)
    op = store.reserve(owner, proof, scope(owner), operation_key, 1, 1024)["id"]
    parts = open_parts(store, op, 1)
    parts[0].write(b"crash-injection-input")
    injected("partial_upload")
    store.accept(owner, proof, op, seal_parts(store, op, parts, ["fixture.bin"]))
    job = store.db.execute("SELECT id FROM jobs WHERE owner=?", (owner,)).fetchone()[0]
    store.cancel(owner, proof, job)
    raise AssertionError("Expected a fault injection")


def child(*args, expected=93):
    invocation = subprocess.run([sys.executable, __file__, *args], text=True,
                                capture_output=True, timeout=15)
    assert invocation.returncode == expected, (args, invocation.stdout, invocation.stderr, invocation.returncode)
    return invocation.stdout


async def request(method, path, headers=None, body=b"", *, peer="10.0.0.2", scheme="https", chunks=None):
    given = [("host", "queue.example.test:9443"), *(headers or {}).items()]
    request_scope = {"type": "http", "app": app, "http_version": "1.1", "scheme": scheme, "method": method,
                     "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"",
                     "client": (peer, 57000), "server": ("queue.example.test", 9443),
                     "headers": [(k.encode(), v.encode()) for k, v in given]}
    outgoing = []
    received = False

    async def receive():
        nonlocal received
        if chunks is not None:
            return await chunks()
        if received:
            return {"type": "http.disconnect"}
        received = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        outgoing.append(message)

    await app(request_scope, receive, send)
    start, *rest = outgoing
    content = b"".join(item.get("body", b"") for item in rest)
    return start["status"], dict(start["headers"]), json.loads(content) if content else {}


def multipart(contents):
    return (b'--sample\r\nContent-Disposition: form-data; name="files"; filename="probe.bin"\r\n'
            b'Content-Type: application/octet-stream\r\n\r\n' + contents + b'\r\n--sample--\r\n')


async def api_suite():
    configure_transport()
    async with app.router.lifespan_context(app):
        async def enroll():
            status, headers, dto = await request("POST", PREFIX + "/sessions", MUTATE)
            assert status == 201, dto
            cookie = headers[b"set-cookie"].decode()
            assert all(flag in cookie for flag in ("__Host-catq-", "Secure", "HttpOnly", "SameSite=strict", "Path=/"))
            assert "Domain=" not in cookie and "Expires=" not in cookie and "Max-Age=" not in cookie
            return dto["owner"], cookie.partition(";")[0]

        owner, cookie = await enroll()
        foreign, visitor = await enroll()
        assert (await request("POST", PREFIX + "/sessions", {**MUTATE, "origin": "https://queue.example.test"}))[0] == 403
        assert (await request("POST", PREFIX + "/sessions", {**MUTATE, "x-forwarded-proto": "https"}))[0] == 403
        app.state.queue_origin = QueueOrigin(ORIGIN, "10.0.0.2")
        forwarded = {"cookie": cookie, "x-forwarded-host": "queue.example.test:9443", "x-forwarded-proto": "https"}
        assert (await request("GET", PREFIX + "/sessions", forwarded, scheme="http"))[2] == {"owners": [owner]}
        assert (await request("GET", PREFIX + "/sessions", forwarded, scheme="http", peer="10.0.0.3"))[0] == 403
        app.state.queue_origin = QueueOrigin(ORIGIN)
        assert (await request("POST", PREFIX + "/sessions", {**MUTATE, "authorization": "Bearer invalid"}))[0] == 400
        assert (await request("GET", PREFIX + "/sessions", {"cookie": f"{cookie}; {cookie}"}))[0] == 400
        assert (await request("POST", "/api/convert"))[0] == 503

        body = multipart(b"first private payload")
        intake = {**MUTATE, "cookie": cookie, "content-type": "multipart/form-data; boundary=sample",
                  "content-length": str(len(body)), "x-file-count": "1", "idempotency-key": key()}
        accepted = await request("POST", scope(owner), intake, body)
        assert accepted[0] == 202 and not accepted[2]["replayed"], accepted
        replay = await request("POST", scope(owner), intake, multipart(b"other private payload"))
        assert replay[0] == 202 and replay[2]["replayed"] and replay[2]["batch"] == accepted[2]["batch"]
        assert (await request("POST", scope(owner), {**intake, "x-file-count": "2"}, body))[0] == 409
        assert (await request("POST", scope(owner), {**intake, "x-file-count": "9"}, body))[0] == 413
        assert (await request("POST", scope(owner), {**intake, "content-length": "9999999999"}, body))[0] == 413
        assert (await request("POST", scope(owner), {**intake, "x-file-count": "2", "idempotency-key": key()}, body))[0] == 400

        lookup = PREFIX + f"/owners/{owner}/operations"
        scope_headers = {"cookie": cookie, "idempotency-key": intake["idempotency-key"],
                         "x-operation-method": "POST", "x-operation-kind": "intake", "x-operation-target": scope(owner)}
        assert (await request("GET", lookup, scope_headers))[2]["batch"] == accepted[2]["batch"]
        assert (await request("GET", lookup, {**scope_headers, "x-operation-target": scope(foreign)}))[0] == 404
        batch = f"{scope(owner)}/{accepted[2]['batch']}"
        assert (await request("GET", batch, {"cookie": visitor}))[0] == 404
        dto = (await request("GET", batch, {"cookie": cookie}))[2]
        assert dto["jobs"][0]["state"] == "uploaded"
        job = dto["jobs"][0]["id"]
        assert (await request("POST", PREFIX + f"/owners/{owner}/jobs/{job}/cancel", {**MUTATE, "cookie": cookie}))[0] == 204
        assert (await request("GET", batch, {"cookie": cookie}))[2]["jobs"][0]["state"] == "cancelled"

        # Preserve one open intake while a second owner completes and the first is revoked.
        reading = asyncio.Event()
        resume = asyncio.Event()
        first = True

        async def slow():
            nonlocal first
            if first:
                first = False
                reading.set()
                await resume.wait()
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        pending = asyncio.create_task(request("POST", scope(owner), {**intake, "idempotency-key": key()}, chunks=slow))
        await asyncio.wait_for(reading.wait(), 3)
        visitor_intake = {**intake, "cookie": visitor, "idempotency-key": key()}
        assert (await request("POST", scope(foreign), visitor_intake, body))[0] == 202
        assert (await request("DELETE", PREFIX + f"/owners/{owner}", {**MUTATE, "cookie": cookie}))[0] == 204
        resume.set()
        assert (await pending)[0] == 404
        print("PASS queue HTTPS origin, cookie isolation, concurrent owners, intake replay, cancellation and commit-time revocation")


def crash_matrix():
    points = ("reservation_committed", "intake_opened", "partial_upload", "inputs_synced", "inputs_renamed",
              "input_directories_synced", "accept_before_commit", "accept_committed",
              "cleanup_intent", "file_deleted", "accounting_released")
    for point in points:
        identity = json.loads(child("crash", point))
        require_refused()
        approve()
        store = QueueStore(DATA)
        store.open(recovery=True)
        owner, proof, operation_key = identity["owner"], bytes.fromhex(identity["proof"]), identity["key"]
        receipt = store.operation(owner, proof, scope(owner), operation_key)
        expected = "accepted" if point in points[7:] else "failed"
        assert receipt["status"] == expected, (point, receipt)
        replay = store.reserve(owner, proof, scope(owner), operation_key, 1, 1024)
        assert replay["replayed"] and replay["batch"] == receipt["batch"]
        assert not store.db.execute("SELECT 1 FROM storage_entries WHERE cleanup=1 OR kind='incoming'").fetchone()
        store.close()
        store = QueueStore(DATA)
        store.open()
        store.close()
    print("PASS 11 crash boundaries, repeated restart, durable cleanup and lost-response replay")


def publication_and_pressure():
    from PIL import Image

    store = QueueStore(DATA)
    store.open()
    owner, proof = credentials(store)
    op = store.reserve(owner, proof, scope(owner), key(), 1, 8192)["id"]
    image = io.BytesIO()
    Image.new("RGB", (24, 24), "green").save(image, format="PNG")
    parts = open_parts(store, op, 1)
    parts[0].write(image.getvalue())
    batch = store.accept(owner, proof, op, seal_parts(store, op, parts, ["image.png"]))
    job = store.batch(owner, proof, batch)["jobs"][0]["id"]
    generation = key()
    with store.transaction():
        # Seed a trusted claim solely for the storage/publication qualification.
        for state in ("identifying", "ready", "queued", "running"):
            store.db.execute("UPDATE jobs SET state=? WHERE id=?", (state, job))
        store.db.execute("INSERT INTO attempts VALUES(?,1,?,?,'convert',?,NULL)",
                         (job, generation, store.lifetime.epoch, store.now() + 30))
    workspace, output = store.reserve_execution_storage(job, generation, 1024 * 1024, 8192)
    attempt = Attempt.create(workspace, DATA.data / "objects" / op / "0", generation=generation)
    finished = attempt.start(store.lifetime, "app.retained_worker:run", 10,
                             arguments=("convert", "png", "jpg")).wait()
    assert finished.outcome is Outcome.SUCCESS
    target, limit = store.publication_target(job, output)
    try:
        store.publication_target(job, output)
    except QueueError as exc:
        assert exc.status == 409
    else:
        raise AssertionError("Concurrent candidate copy claimed the same destination")
    size, fingerprint = copy_candidate(finished, "jpg", target, limit)
    assert target.stat().st_dev != workspace.stat().st_dev
    assert store.batch(owner, proof, batch)["jobs"][0]["state"] == "running"
    store.commit_publication(job, output, finished, size, fingerprint)
    store.release_copy_claim(output)
    assert not workspace.exists() and store.batch(owner, proof, batch)["jobs"][0]["state"] == "completed"
    store.close()
    store = QueueStore(DATA)
    store.open()
    assert target.exists()
    data_pressure = DATA.data / 'disposable-pressure'
    scratch = os.statvfs(DATA.data)
    try:
        with data_pressure.open('xb') as stream:
            os.posix_fallocate(stream.fileno(), 0, scratch.f_bavail * scratch.f_frsize - 1024 * 1024)
        try:
            store.reserve(owner, proof, scope(owner), key(), 1, 2 * 1024 * 1024)
        except QueueError as exc:
            assert exc.status == 507
        else:
            raise AssertionError('Data exhaustion admitted an upload')
    finally:
        data_pressure.unlink(missing_ok=True)
        sync_directory(DATA.data)
    # Both block and inode ceilings are physically enforced. The independent DB remains writable.
    pressure = DATA.workspace / "pressure"
    pressure.mkdir()
    try:
        try:
            with (pressure / "bytes").open("wb", buffering=0) as stream:
                for _ in range(32):
                    stream.write(bytes(1024 * 1024))
        except OSError as exc:
            assert exc.errno == errno.ENOSPC
        else:
            raise AssertionError("Workspace block limit not enforced")
        (pressure / "bytes").unlink()
        try:
            for index in range(640):
                (pressure / str(index)).touch(exist_ok=False)
        except OSError as exc:
            assert exc.errno == errno.ENOSPC
        else:
            raise AssertionError("Workspace inode limit not enforced")
        credentials(store)
    finally:
        for item in pressure.iterdir():
            item.unlink()
        pressure.rmdir()
        sync_directory(DATA.workspace)
    with store.transaction():
        store.db.execute("UPDATE jobs SET expires=? WHERE id=?", (store.now() - 1, job))
    store.sweep()
    assert not target.exists()
    store.close()
    print("PASS cross-filesystem result copy, synchronized publication, recovery, expiry and workspace block/inode limits")


def invalid_stores():
    store = QueueStore(DATA)
    store.open()
    try:
        with replace(DATA, control=Path("/queue-other")).open():
            raise AssertionError("Shared datastore admitted while locked")
    except BlockingIOError:
        pass

    # Fill an intentionally reduced page budget and verify transaction rollback.
    pages = store.db.execute("PRAGMA page_count").fetchone()[0]
    store.db.execute(f"PRAGMA max_page_count={pages}")
    try:
        with store.transaction():
            store.db.execute("CREATE TABLE test_pressure(payload BLOB)")
            store.db.execute("INSERT INTO test_pressure VALUES(zeroblob(100000))")
    except sqlite3.OperationalError as exc:
        assert exc.sqlite_errorcode == sqlite3.SQLITE_FULL
    else:
        raise AssertionError("SQLite page ceiling did not stop allocation")
    assert store.db.execute("SELECT 1 FROM sqlite_schema WHERE name='test_pressure'").fetchone() is None
    store.db.execute(f"PRAGMA max_page_count={DB_PAGES}")
    row = store.db.execute("SELECT object_key FROM storage_entries WHERE kind='input' LIMIT 1").fetchone()
    path = DATA.data / "objects" / row["object_key"]
    content = path.read_bytes()
    store.close()

    marker = DATA.control / "lifetime.json"
    parked = marker.with_suffix(".hold")
    marker.rename(parked)
    require_refused()
    parked.rename(marker)
    require_refused(initialize=True)
    identity = DATA.workspace / ".queue-store"
    parked = identity.with_suffix(".hold")
    identity.rename(parked)
    sync_json(identity, {"store": uuid.uuid4().hex})
    require_refused()
    identity.unlink()
    parked.rename(identity)

    database = DATA.control / "queue.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA user_version=99")
    require_refused()
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA user_version=1")
    approve()
    store = QueueStore(DATA)
    store.open(recovery=True)
    store.close()

    # Kill a process after it consumed approval but before it opened SQLite.
    child("crash", "reservation_committed")
    previous = approve()
    child("crash", "epoch_committed", "recover")
    sync_json(DATA.control / "recover.json", previous)
    require_refused(recovery=True)
    approve()
    store = QueueStore(DATA)
    store.open(recovery=True)
    store.close()

    path.chmod(0o600)
    path.write_bytes(bytes([content[0] ^ 1]) + content[1:])
    path.chmod(0o400)
    require_refused()
    path.chmod(0o600)
    path.write_bytes(content)
    path.chmod(0o400)
    approve()
    store = QueueStore(DATA)
    store.open(recovery=True)
    store.close()
    missing = path.with_suffix('.held')
    path.rename(missing)
    require_refused()
    missing.rename(path)
    approve()
    store = QueueStore(DATA)
    store.open(recovery=True)
    store.close()
    with sqlite3.connect(database) as db:
        db.execute("DELETE FROM storage_entries WHERE object_key=?", (row["object_key"],))
    require_refused()
    print("PASS concurrent mount fencing, missing and mismatched identity, incompatible schema, journal pressure, "
          "approval replay, same-size corruption, missing input and missing reservation")


def init_failure():
    child("crash", "schema_before_commit", "init")
    require_refused()
    require_refused(initialize=True)
    approve()
    require_refused(recovery=True)
    print("PASS interrupted initial schema refuses recreation and admissions")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        if sys.argv[1] == "init-failure":
            init_failure()
        else:
            crash(*sys.argv[2:])
    else:
        require_container_foreground()
        asyncio.run(api_suite())
        crash_matrix()
        publication_and_pressure()
        invalid_stores()
