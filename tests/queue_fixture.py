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
import threading
import time
import signal
import uuid
import zipfile
from dataclasses import replace
from pathlib import Path

from app.main import app
from app.queue_api import QueueOrigin, configure_transport, open_parts, seal_parts
from app.queue_storage import DB_PAGES, MIB, QueueMounts, sync_directory, sync_json
from app.queue_runner import QueueRunner
from app.queue_publication import copy_candidate
from app.queue_store import APPLICATION_ID, JOB_TRANSITION, SCHEMA, SCHEMA_VERSION, QueueError, QueueStore, proof_digest
from app.queue_store import MAX_MUTATIONS, MAX_OWNER_MUTATIONS, MUTATION_TTL
from app.recovery_fence import Lifetime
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


def fill_mutation_receipts(store, owner, count):
    with store.transaction():
        for _ in range(count):
            store.db.execute("INSERT INTO mutations VALUES(?,?,?,?,?,?,?,?)", (
                owner, 'POST', 'schedule', scope(owner), key(), '0' * 64, '{}',
                store.now() + MUTATION_TTL,
            ))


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


async def request(method, path, headers=None, body=b"", *, peer="10.0.0.2", scheme="https", chunks=None,
                  raw=False, observe=None):
    given = [("host", "queue.example.test:9443"), *(headers or {}).items()]
    request_scope = {"type": "http", "app": app, "asgi": {"version":"3.0","spec_version":"2.4"}, "http_version": "1.1", "scheme": scheme, "method": method,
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
        if observe is not None:
            await observe(message)
        outgoing.append(message)

    await app(request_scope, receive, send)
    start, *rest = outgoing
    content = b"".join(item.get("body", b"") for item in rest)
    return start["status"], dict(start["headers"]), content if raw else json.loads(content) if content else {}


def multipart(contents, filename="probe.bin"):
    return (f'--sample\r\nContent-Disposition: form-data; name="files"; filename="{filename}"\r\n'.encode()
            + b'Content-Type: application/octet-stream\r\n\r\n' + contents + b'\r\n--sample--\r\n')


async def api_suite():
    configure_transport()
    async with app.router.lifespan_context(app):
        # Keep the 004B-2 intake fixture independent of dispatch.
        app.state.queue_runner.stopping = True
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


async def batch_suite():
    configure_transport()
    async with app.router.lifespan_context(app):
        app.state.queue_runner.stopping = True
        store = app.state.queue

        async def session():
            status, headers, dto = await request("POST", PREFIX + "/sessions", MUTATE)
            assert status == 201, dto
            return dto["owner"], headers[b"set-cookie"].decode().partition(";")[0]

        owner, cookie = await session()
        _, foreign_cookie = await session()
        # Both listing and bootstrap must expire stale browser cookies; stale proofs do not count towards enrollment.
        stale = [await session() for _ in range(4)]
        def expire():
            with store.transaction():
                store.db.executemany("UPDATE owners SET expires=0 WHERE id=?", [(item[0],) for item in stale])
        await store.call(expire)
        stale_cookies = "; ".join(value for _, value in stale)
        cleared = []
        async def observe(message):
            if message["type"] == "http.response.start":
                cleared.extend(value for name, value in message["headers"] if name == b"set-cookie")
        check = {"cookie": stale_cookies}
        assert (await request("GET", PREFIX + "/sessions", check, observe=observe))[2] == {"owners": []}
        assert len(cleared) == 4 and all(b"Max-Age=0" in value for value in cleared)
        cleared.clear()
        assert (await request("POST", PREFIX + "/sessions", check | MUTATE, observe=observe))[0] == 201
        assert len(cleared) == 5 and sum(b"Max-Age=0" in value for value in cleared) == 4

        raw = cookie.split("=", 1)[1]
        proof = proof_digest(owner, raw)
        auth = {"cookie": cookie}

        def prepare():
            op = store.reserve(owner, proof, scope(owner), key(), 3, 1024)["id"]
            parts = open_parts(store, op, 3)
            for part in parts:
                part.write(b"synthetic input for scheduler-only state test")
            batch = store.accept(owner, proof, op, seal_parts(store, op, parts, ["one.png", "two.png", "three.wav"]))
            for fmt in ("png", "png", "wav"):
                claim = store.claim()
                assert claim["kind"] == "probe" and store.claim() is None
                store.settle(claim["id"], claim["generation"], detected={
                    "status": "identified", "format": fmt, "characteristics": {"has_audio": True},
                })
            return batch
        batch = await store.call(prepare)
        path = scope(owner) + "/" + batch
        code, headers, snapshot = await request("GET", path, auth)
        assert code == 200
        first, second, third = [job["id"] for job in snapshot["jobs"]]
        conditional = {"if-none-match": headers[b"etag"].decode()}
        assert (await request("GET", path, auth | conditional))[0] == 304
        assert (await request("GET", path, {"cookie": foreign_cookie} | conditional))[0] == 404
        _, _, preview = await request("GET", path + "/preview", auth)
        jpg = next(option for option in preview["outputs"] if option["output"] == "jpg")
        assert set(jpg["jobs"]) == {first, second}
        idem = key()
        headers = auth | MUTATE | {"idempotency-key": idem, "content-type": "application/json"}

        async def schedule(values):
            return await request("POST", path + "/schedule", headers, json.dumps(values).encode())

        status, _, errors = await schedule({first: "png.to.jpg", third: "png.to.jpg"})
        assert status == 409 and set(errors["jobs"]) == {third}
        assert (await request("GET", path, auth | conditional))[0] == 304
        selected_webp = {"edge": "png.to.webp", "options": {"lossless": True}}
        selected_jpg = {"edge": "png.to.jpg", "options": {"quality": 81, "background": "#123456"}}
        conflicting = {"edge": "png.to.webp", "options": {"lossless": True, "quality": 80}}
        assert (await schedule({first: selected_jpg, second: conflicting}))[0] == 409
        assert (await request("GET", path, auth | conditional))[0] == 304
        selections = {second: selected_webp, first: selected_jpg}
        status, _, receipt = await schedule(selections)
        assert status == 202 and receipt["jobs"] == [first, second]
        assert (await request("GET", path, auth | conditional))[0] == 200
        assert (await schedule(selections | {second: "png.to.bmp"}))[0] == 409
        assert (await schedule(selections | {second: conflicting}))[0] == 409
        jobs = (await request("GET", path, auth))[2]["jobs"]
        assert [job["accepted_options"] for job in jobs[:2]] == [selected_jpg["options"], selected_webp["options"]]
        lookup = scope(owner).removesuffix("/batches") + "/operations"
        operation = {"idempotency-key": idem, "x-operation-method": "POST",
                     "x-operation-kind": "schedule", "x-operation-target": path}
        assert (await request("GET", lookup, auth | operation))[2] == receipt
        assert (await request("GET", lookup, auth | operation | {"x-operation-kind": "cancel"}))[0] == 404

        def dispatch():
            with store.transaction():
                store.db.execute("UPDATE jobs SET policy='retired-policy' WHERE id=?", (first,))
            claim = store.claim()
            assert claim["id"] == second and claim["kind"] == "convert" and store.claim() is None
            assert json.loads(claim["raw_options"]) == {"lossless": True}
            assert store.job(owner, proof, first)["failure"] == "capability_changed"
            store.settle(second, claim["generation"], interrupted=True)
        await store.call(dispatch)
        assert (await schedule({first: selected_jpg, second: selected_webp}))[2] == receipt
        job_path = scope(owner).removesuffix("/batches") + "/jobs/" + second
        retry_headers = auth | MUTATE | {"idempotency-key": key()}
        retry = await request("POST", job_path + "/retry", retry_headers)
        assert retry[0] == 202
        assert (await request("POST", job_path + "/retry", retry_headers))[2] == retry[2]
        assert (await request("POST", job_path + "/retry", retry_headers | {"idempotency-key": key()}))[0] == 409
        policy = await store.call(lambda: store.db.execute("SELECT policy FROM jobs WHERE id=?", (second,)).fetchone()[0])
        assert policy == 'retained-v2:{"lossless":true}'
        await store.call(fill_mutation_receipts, store, owner, MAX_OWNER_MUTATIONS - 2)
        assert (await request("POST", path + "/schedule", headers | {"idempotency-key": key()},
                              json.dumps(selections).encode()))[0] == 429
        release_headers = auth | MUTATE | {"idempotency-key": idem}
        assert (await request("POST", path + "/cancel", release_headers | {"cookie": foreign_cookie}))[0] == 404
        cancellations = await asyncio.gather(*(
            request("POST", path + "/cancel", release_headers) for _ in range(4)))
        assert all(code == 202 and dto == cancellations[0][2] for code, _, dto in cancellations)
        states = [job["state"] for job in (await request("GET", path, auth))[2]["jobs"]]
        assert states == ["failed", "cancelled", "cancelled"]
        assert (await request("GET", lookup, auth | operation | {"x-operation-kind": "cancel"}))[0] == 404
        assert (await request("GET", lookup, auth | operation))[2] == receipt
        print("PASS scoped batch receipts, atomic selection, ETags, stale sessions, one retry and concurrent quota-limited cancellation")


async def wait_state(path, auth, desired):
    async with asyncio.timeout(10):
        while True:
            response = (await request('GET', path, auth))[2]
            if response.get('state') == desired:
                return response
            if response.get('state') in {'failed','cancelled','expired'}:
                raise AssertionError(response)
            await asyncio.sleep(0.04)


async def office_batch_suite():
    configure_transport()
    async with app.router.lifespan_context(app):
        status, headers, created = await request("POST", PREFIX + "/sessions", MUTATE)
        assert status == 201, created
        owner = created["owner"]
        auth = {"cookie": headers[b"set-cookie"].decode().partition(";")[0]}
        mutation = auth | MUTATE
        content = multipart(br"{\rtf1\ansi Durable editable Office text.\par Second paragraph.}", "misleading.jpg")
        intake = mutation | {
            "content-type": "multipart/form-data; boundary=sample",
            "content-length": str(len(content)),
            "x-file-count": "1",
            "idempotency-key": key(),
        }
        status, _, receipt = await request("POST", scope(owner), intake, content)
        assert status == 202, receipt
        office_batch = f"{scope(owner)}/{receipt['batch']}"
        office_job = (await request("GET", office_batch, auth))[2]["jobs"][0]["id"]
        office_path = f"{PREFIX}/owners/{owner}/jobs/{office_job}"
        office = await wait_state(office_path, auth, "ready")
        assert office["identification"]["format"] == "rtf"
        assert {item["destination"] for item in office["identification"]["options"]} == {"doc", "docx", "odt", "pdf"}
        for edge, options, expected in (("rtf.to.ods", {}, 409), ("rtf.to.odt", {"quality": 90}, 409),
                                        ("rtf.to.odt", {}, 202)):
            selection = json.dumps({office_job: {"edge": edge, "options": options}}).encode()
            status, _, receipt = await request("POST", office_batch + "/schedule",
                mutation | {"idempotency-key": key(), "content-type": "application/json"}, selection)
            assert status == expected, receipt
        completed = await wait_state(office_path, auth, "completed")
        assert completed["accepted_options"] == {}
        route = office_path + "/result"
        code, headers, editable = await request("GET", route, auth, raw=True)
        assert code == 200 and headers[b"content-type"] == b"application/vnd.oasis.opendocument.text"
        with zipfile.ZipFile(io.BytesIO(editable)) as package:
            assert b"Durable editable Office text." in package.read("content.xml")
            assert b"Second paragraph." in package.read("content.xml")
        assert (await request("DELETE", route, mutation | {"idempotency-key": key()}))[0] == 204
        print("PASS Office batch scheduling, accepted options and editable result integrity")


async def media_batch_suite():
    import wave

    configure_transport()
    async with app.router.lifespan_context(app):
        runner = app.state.queue_runner
        runner.stopping = True
        store = app.state.queue
        status, headers, created = await request("POST", PREFIX + "/sessions", MUTATE)
        assert status == 201, created
        owner = created["owner"]
        auth = {"cookie": headers[b"set-cookie"].decode().partition(";")[0]}
        mutation = auth | MUTATE
        source = io.BytesIO()
        with wave.open(source, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(8192))
        async def upload_job(raw, name):
            upload = multipart(raw, name)
            intake = mutation | {"content-type": "multipart/form-data; boundary=sample",
                                 "content-length": str(len(upload)), "x-file-count": "1", "idempotency-key": key()}
            accepted, _, receipt = await request("POST", scope(owner), intake, upload)
            assert accepted == 202, receipt
            batch = f"{scope(owner)}/{receipt['batch']}"
            job = (await request("GET", batch, auth))[2]["jobs"][0]["id"]
            return batch, job, f"{PREFIX}/owners/{owner}/jobs/{job}"

        batch, job, path = await upload_job(source.getvalue(), "audio.unspecified")

        async def execute(claim):
            runner.stopping = False
            try:
                await runner.execute(claim)
            finally:
                runner.stopping = True

        claim = await store.call(store.claim)
        assert claim["id"] == job and claim["kind"] == "probe"
        await execute(claim)
        ready = await wait_state(path, auth, "ready")
        edge = next(item for item in ready["identification"]["options"] if item["destination"] == "ogg")
        assert edge["media_settings"]["audio_codec"]["choices"] == ["vorbis", "opus"]
        settings = {"audio_codec": "opus", "audio_kbps": 64, "channels": 2}
        selection = {job: {"edge": edge["id"], "options": settings}}
        for choices, expected in ((selection, 202), ({job: {"edge": edge["id"], "options": {"audio_codec": "vorbis"}}}, 409)):
            status, _, receipt = await request("POST", batch + "/schedule",
                mutation | {"idempotency-key": key(), "content-type": "application/json"},
                json.dumps(choices).encode())
            assert status == expected, receipt
        snapshot = (await request("GET", batch, auth))[2]["jobs"][0]
        assert snapshot["accepted_options"] == settings
        attempt = await store.call(store.claim)
        assert json.loads(attempt["raw_options"]) == settings
        await runner.settle(attempt, interrupted=True)
        assert (await request("POST", path + "/retry", mutation | {
            "idempotency-key": key(), "x-conversion-options": '{"channels":1}'}))[0] == 400
        assert (await request("POST", path + "/retry", mutation | {"idempotency-key": key()}))[0] == 202

        retried = await store.call(store.claim)
        assert retried["raw_options"] == attempt["raw_options"]
        await execute(retried)
        complete = await wait_state(path, auth, "completed")
        assert complete["accepted_options"] == settings
        status, headers, output = await request("GET", path + "/result", auth, raw=True)
        assert status == 200 and headers[b"content-type"] == b"application/octet-stream"
        assert output.startswith(b"OggS") and b"OpusHead" in output[:256]
        assert (await request("DELETE", path + "/result", mutation | {"idempotency-key": key()}))[0] == 204
        with_video = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x48:r=25:d=1",
            "-c:v", "libx264", "-threads", "1", "-f", "matroska", "pipe:1",
        ], timeout=10)
        batch, job, path = await upload_job(with_video, "video.unspecified")
        await execute(await store.call(store.claim))
        await wait_state(path, auth, "ready")
        status, _, response = await request("POST", batch + "/schedule",
            mutation | {"idempotency-key": key(), "content-type": "application/json"},
            json.dumps({job: "mkv.to.ts"}).encode())
        assert status == 202, response
        await execute(await store.call(store.claim))
        await wait_state(path, auth, "completed")
        status, _, output = await request("GET", path + "/result", auth, raw=True)
        assert status == 200 and output[:1] == output[188:189] == output[376:377] == b"\x47"
        assert (await request("DELETE", path + "/result", mutation | {"idempotency-key": key()}))[0] == 204
        print("PASS durable media settings, immutable scheduling, authorized retry, Opus and TS results")

        import tarfile
        import zipfile

        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as archive:
            contents = b"archive options survive retry"
            info = tarfile.TarInfo("fixture.txt")
            info.size = len(contents)
            archive.addfile(info, io.BytesIO(contents))
        batch, job, path = await upload_job(raw.getvalue(), "archive.tar.gz")
        await execute(await store.call(store.claim))
        ready = await wait_state(path, auth, "ready")
        assert ready["identification"]["format"] == "tgz" and ready["identification"]["warning"] is None
        edge = next(item for item in ready["identification"]["options"] if item["destination"] == "zip")
        assert edge["archive_settings"]["compression_method"]["choices"] == ["deflate", "store"]
        settings = {"compression_method": "store"}
        schedule_headers = mutation | {"idempotency-key": key(), "content-type": "application/json"}
        selection = {job: {"edge": edge["id"], "options": settings}}
        assert (await request("POST", batch + "/schedule", schedule_headers, json.dumps(selection).encode()))[0] == 202
        assert (await request("GET", batch, auth))[2]["jobs"][0]["accepted_options"] == settings
        attempt = await store.call(store.claim)
        await runner.settle(attempt, interrupted=True)
        assert (await request("POST", path + "/retry", mutation | {"idempotency-key": key()}))[0] == 202
        retried = await store.call(store.claim)
        assert json.loads(retried["raw_options"]) == settings
        await execute(retried)
        done = await wait_state(path, auth, "completed")
        assert done["accepted_options"] == settings
        assert (await request("GET", path + "/result", {}, raw=True))[0] == 404
        status, headers, output = await request("GET", path + "/result", auth, raw=True)
        assert status == 200 and headers[b"content-disposition"].endswith(b"archive.zip")
        with zipfile.ZipFile(io.BytesIO(output)) as archive:
            assert archive.getinfo("fixture.txt").compress_type == zipfile.ZIP_STORED
            assert archive.read("fixture.txt") == contents
        assert (await request("DELETE", path + "/result", mutation | {"idempotency-key": key()}))[0] == 204
        print("PASS durable archive settings, authorized retry, owner isolation and native download")


async def background_suite():
    from PIL import Image

    configure_transport()
    async with app.router.lifespan_context(app):
        store = app.state.queue
        _, headers, created = await request('POST', PREFIX + '/sessions', MUTATE)
        owner = created['owner']
        auth = {'cookie': headers[b'set-cookie'].decode().partition(';')[0]}
        _, headers, other = await request('POST', PREFIX + '/sessions', MUTATE)
        foreign = {'cookie': headers[b'set-cookie'].decode().partition(';')[0]}
        mutation = auth | MUTATE
        image = io.BytesIO()
        Image.new('RGBA', (48,24), (0, 0, 0, 0)).save(image, format='PNG')
        body = multipart(image.getvalue())

        async def upload():
            headers = dict(mutation, **{'content-type':'multipart/form-data; boundary=sample',
                        'content-length':str(len(body)), 'x-file-count':'1', 'idempotency-key':key()})
            status, _, receipt = await request('POST', scope(owner), headers, body)
            assert status == 202, receipt
            batch = f"{scope(owner)}/{receipt['batch']}"
            job = (await request('GET', batch, auth))[2]['jobs'][0]['id']
            return f'{PREFIX}/owners/{owner}/jobs/{job}', job

        async def result_path(job):
            item = await store.call(lambda: store.db.execute("SELECT object_key FROM storage_entries WHERE job=? AND kind='result'", (job,)).fetchone()[0])
            return DATA.data / 'results' / item

        schedule = mutation | {'x-conversion-edge':'png.to.jpg',
                               'x-conversion-options': json.dumps({'quality': 95, 'background': '#209060'})}
        path, job = await upload()
        ready = await wait_state(path, auth, 'ready')
        assert ready['identification']['format'] == 'png'
        assert 'png.to.jpg' in {item['id'] for item in ready['identification']['options']}
        assert (await request('GET', path, foreign))[0] == 404
        assert (await request('GET', f'{PREFIX}/owners/{owner}/batches', auth))[2]['batches']
        assert (await request('POST', path+'/schedule', mutation | {'x-conversion-edge':'png.to.mp3'}))[0] == 422
        assert (await request('POST', path+'/schedule', schedule))[0] == 202
        await wait_state(path, auth, 'completed')
        route = path + '/result'
        code, headers, image_result = await request('GET', route, auth, raw=True)
        assert code == 200 and image_result.startswith(b'\xff\xd8\xff')
        with Image.open(io.BytesIO(image_result)) as decoded:
            assert all(abs(a - b) < 5 for a, b in zip(decoded.getpixel((20, 12)), (32, 144, 96)))
        assert headers[b'cache-control'] == b'no-store' and b'attachment' in headers[b'content-disposition']
        assert (await request('GET', route, auth | {'range':'bytes=0-5'}))[0] == 416
        retained = await result_path(job)
        retained.chmod(0o600)
        retained.write_bytes(image_result[:-1] + bytes([image_result[-1] ^ 1]))
        assert (await request('GET', route, auth))[0] == 409
        retained.write_bytes(image_result)
        displaced = retained.with_suffix('.held')
        retained.rename(displaced)
        assert (await request('GET', route, auth))[0] == 409
        retained.symlink_to(displaced)
        assert (await request('GET', route, auth))[0] == 409
        retained.unlink()
        displaced.rename(retained)
        retained.chmod(0o400)

        opened, proceed = asyncio.Event(), asyncio.Event()
        async def hold_send(message):
            if message['type'] == 'http.response.body' and message.get('body'):
                opened.set()
                await proceed.wait()
        download = asyncio.create_task(request('GET', route, auth, raw=True, observe=hold_send))
        await asyncio.wait_for(opened.wait(), 4)
        for _ in range(MAX_MUTATIONS // MAX_OWNER_MUTATIONS):
            receipt_owner, _ = await store.call(credentials, store)
            await store.call(fill_mutation_receipts, store, receipt_owner, MAX_OWNER_MUTATIONS)
        data_pressure = DATA.data / 'deletion-pressure'
        try:
            with data_pressure.open('xb') as stream:
                free = os.statvfs(DATA.data)
                os.posix_fallocate(stream.fileno(), 0, free.f_bavail * free.f_frsize - MIB)
            assert (await request('DELETE', route, foreign | MUTATE | {'idempotency-key': key()}))[0] == 404
            deletions = await asyncio.gather(*(
                request('DELETE', route, mutation | {'idempotency-key': key()}) for _ in range(4)))
            assert all(code == 204 for code, _, _ in deletions)
        finally:
            data_pressure.unlink(missing_ok=True)
        assert retained.exists() and (await request('GET', route, auth))[0] == 404
        proceed.set()
        assert (await download)[2] == image_result
        assert not retained.exists()
        assert await store.call(lambda: store.db.execute("SELECT count(*) FROM mutations").fetchone()[0]) == MAX_MUTATIONS
        await store.call(lambda: store.db.execute("DELETE FROM mutations"))

        path, job = await upload()
        await wait_state(path, auth, 'ready')
        assert (await request('POST', path+'/schedule', schedule))[0] == 202
        await wait_state(path, auth, 'completed')
        def expire_result():
            with store.transaction():
                store.db.execute("UPDATE jobs SET expires=0 WHERE id=?", (job,))
            store.sweep()
        await store.call(expire_result)
        assert (await request('GET', path+'/result', auth))[0] == 410
        assert (await request('GET', path+'/result', foreign))[0] == 404
        await wait_state(path, auth, 'expired')

        path, job = await upload()
        await wait_state(path, auth, 'ready')
        reached, allow = threading.Event(), threading.Event()
        def pause(point):
            if point == 'output_copied':
                reached.set()
                assert allow.wait(5)
        store.fault = pause
        assert (await request('POST', path+'/schedule', schedule))[0] == 202
        assert await asyncio.to_thread(reached.wait, 5)
        control_pressure = DATA.control / 'cancellation-pressure'
        try:
            with control_pressure.open('xb') as stream:
                free = os.statvfs(DATA.control)
                os.posix_fallocate(stream.fileno(), 0, free.f_bavail * free.f_frsize - 4 * MIB)
            assert (await request('POST', PREFIX + '/sessions', MUTATE))[0] == 507
            assert (await request('POST', path+'/cancel', mutation | {'idempotency-key': key()}))[0] == 204
        finally:
            control_pressure.unlink(missing_ok=True)
            allow.set()
        await wait_state(path, auth, 'cancelled')
        assert (await request('GET', path+'/result', auth))[0] == 404
        store.fault = lambda _: None

        path, job = await upload()
        await wait_state(path, auth, 'ready')
        assert (await request('POST', path+'/schedule', schedule))[0] == 202
        await wait_state(path, auth, 'completed')
        async def broken(message):
            if message['type'] == 'http.response.body':
                raise OSError('synthetic disconnect')
        assert (await request('GET', path+'/result', auth, raw=True, observe=broken))[0] == 200
        assert await store.call(lambda: not store.pins)
        page_cap_path, page_cap_job = await upload()
        await wait_state(page_cap_path, auth, 'ready')
        def cap_receipt_growth():
            with store.transaction():
                store.db.execute("CREATE TABLE mutation_pressure (value BLOB)")
                store.db.execute("""CREATE TRIGGER grow_mutation AFTER INSERT ON mutations BEGIN
                    INSERT INTO mutation_pressure VALUES(zeroblob(1048576)); END""")
            pages = store.db.execute("PRAGMA page_count").fetchone()[0]
            store.db.execute(f"PRAGMA max_page_count={pages + 8}")

        await store.call(cap_receipt_growth)
        release = mutation | {'idempotency-key': key()}
        assert (await request('POST', page_cap_path+'/schedule', schedule | {'idempotency-key': key()}))[0] == 507
        await wait_state(page_cap_path, auth, 'ready')
        assert (await request('POST', page_cap_path+'/cancel', release))[0] == 204
        assert (await request('POST', page_cap_path+'/cancel', release))[0] == 204
        await wait_state(page_cap_path, auth, 'cancelled')
        assert await store.call(lambda: not store.db.execute(
            "SELECT 1 FROM storage_entries WHERE job=?", (page_cap_job,)).fetchone())
        assert await store.call(lambda: store.db.execute("SELECT count(*) FROM mutations").fetchone()[0]) == 0
        opened.clear()
        proceed.clear()
        stream = asyncio.create_task(request('GET', path+'/result', auth, raw=True, observe=hold_send))
        await asyncio.wait_for(opened.wait(), 4)
        assert (await request('DELETE', f'{PREFIX}/owners/{owner}', mutation))[0] == 204
        assert (await asyncio.wait_for(stream, 3))[2] == b''
        assert await store.call(lambda: not store.pins)
        print('PASS background execution, release races, full global receipt and SQLite page quotas, data and control pressure')


def crash_pixels(store, owner, proof):
    from PIL import Image
    fixture = io.BytesIO()
    Image.new('RGB', (64,32), 'green').save(fixture, format='PNG')
    receipt = store.reserve(owner, proof, scope(owner), key(), 1, 8192)
    parts = open_parts(store, receipt['id'], 1)
    parts[0].write(fixture.getvalue())
    batch = store.accept(owner, proof, receipt['id'], seal_parts(store, receipt['id'], parts, ['probe.png']))
    return store.batch(owner, proof, batch)['jobs'][0]['id']


async def execution_crash(phase, external=False):
    configure_transport()
    async with app.router.lifespan_context(app):
        app.state.queue_runner.stopping = True
        store = app.state.queue
        owner, proof = await store.call(credentials, store)
        job = await store.call(crash_pixels, store, owner, proof)
        descriptor = {'owner':owner, 'proof':proof.hex(), 'job':job}
        sync_json(Path('/queue-other/case.json'), descriptor)
        probe = phase.startswith('probe:')
        checkpoint = phase.partition(':')[2] if probe else phase
        armed = threading.Event()
        gate = threading.Event()
        writing = threading.Event()
        if probe:
            armed.set()

        def inject(point):
            if phase == 'cancellation_committed' and point == 'output_copied':
                writing.set()
                gate.wait(6)
            if armed.is_set() and point == checkpoint:
                print(f'CRASH READY {phase}', flush=True)
                if external:
                    time.sleep(20)
                    raise AssertionError('External container kill did not occur')
                os.kill(os.getpid(), signal.SIGKILL)

        store.fault = inject
        runner = QueueRunner(store)
        task = asyncio.create_task(runner.run())
        try:
            if not probe:
                while (await store.call(store.job,owner,proof,job))['state'] != 'ready':
                    await asyncio.sleep(0.02)
                armed.set()
                await store.call(store.schedule, owner, proof, job, 'png.to.jpg')
                runner.notify()
                if phase == 'cancellation_committed':
                    assert await asyncio.to_thread(writing.wait, 5)
                    await store.call(store.cancel, owner, proof, job)
                if phase.startswith('download_pin'):
                    while (await store.call(store.job,owner,proof,job))['state'] != 'completed':
                        await asyncio.sleep(0.02)
                    pin = await store.call(store.acquire_pin, owner, proof, job)
                    await store.call(store.release_pin, pin['token'])
            await asyncio.wait_for(asyncio.shield(task), 8)
            raise AssertionError('Execution fault not reached')
        finally:
            gate.set()
            runner.stopping = True
            runner.notify()
            await task


def execution_recover(phase):
    descriptor = json.loads(Path('/queue-other/case.json').read_bytes())
    owner, proof, job = descriptor['owner'], bytes.fromhex(descriptor['proof']), descriptor['job']
    require_refused()
    approve()
    store = QueueStore(DATA)
    store.open(recovery=True)
    state = store.job(owner, proof, job)['state']
    if phase.startswith('probe:'):
        expected = 'ready' if phase.endswith('attempt_committed') else 'uploaded'
    elif phase == 'conversion_scheduled':
        expected = 'queued'
    elif phase in ('publication_committed','download_pin_acquired','download_pin_released'):
        expected = 'completed'
    elif phase == 'cancellation_committed':
        expected = 'cancelled'
    else:
        expected = 'interrupted'
    assert state == expected, (phase,state,expected)
    assert not store.db.execute("SELECT 1 FROM storage_entries WHERE kind IN ('workspace','publication')").fetchone()
    assert not store.pins
    assert bool(list((DATA.data / 'results').iterdir())) == (state == 'completed')
    if state == 'interrupted':
        old = store.db.execute("SELECT generation FROM attempts WHERE job=? AND kind='convert'", (job,)).fetchone()[0]
        assert store.schedule(owner, proof, job, '', True)['retry_used'] == 1
        try:
            store.schedule(owner, proof, job, '', True)
        except QueueError as exc:
            assert exc.status == 409
        else:
            raise AssertionError('Replay accepted a second conversion retry')
        claim = store.claim()
        assert claim['generation'] != old and store.claim() is None
        try:
            store.settle(job, old, failure='stale')
        except QueueError as exc:
            assert exc.status == 409
        else:
            raise AssertionError('Stale attempt changed a new claim')
        store.settle(job, claim['generation'], failure='test')
    store.close()
    second = QueueStore(DATA)
    second.open()
    assert not second.db.execute('SELECT 1 FROM attempts WHERE ended IS NULL').fetchone()
    second.close()
    print(f'PASS container recovery {phase} -> {state}')


def scheduler_fairness():
    store = QueueStore(DATA)
    store.open()
    owner_a, proof_a = credentials(store)
    owner_b, proof_b = credentials(store)
    first = crash_pixels(store,owner_a,proof_a)
    second = crash_pixels(store,owner_a,proof_a)
    other = crash_pixels(store,owner_b,proof_b)
    detected = {'status':'identified','format':'png','characteristics':{'width':64,'height':32}}
    claim = store.claim()
    assert claim['id'] == first and claim['kind'] == 'probe' and store.claim() is None
    store.settle(first, claim['generation'], detected=detected)
    assert store.schedule(owner_a,proof_a,first,'png.to.jpg')['state'] == 'queued'
    data_pressure = DATA.data / 'pressure'
    with data_pressure.open('xb') as stream:
        reserve = os.statvfs(DATA.data)
        os.posix_fallocate(stream.fileno(),0,reserve.f_bavail * reserve.f_frsize - MIB)
    try:
        claim = store.claim()
        assert claim['id'] == other and claim['kind'] == 'probe'
        store.settle(other, claim['generation'], detected=detected)
    finally:
        data_pressure.unlink()
        sync_directory(DATA.data)
    claim = store.claim()
    assert claim['id'] == first and claim['kind'] == 'convert'
    store.settle(first,claim['generation'],failure='test')
    claim = store.claim()
    assert claim['id'] == second and claim['kind'] == 'probe'
    store.settle(second,claim['generation'],failure='test')
    store.close()
    print('PASS owner round-robin, FIFO, stage alternation, single workspace and blocked reservation recovery')


def journal_pressure():
    store = QueueStore(DATA)
    store.open()
    with store.transaction():
        store.db.execute('CREATE TABLE journal_fixture(id INTEGER PRIMARY KEY,value BLOB)')
        store.db.executemany('INSERT INTO journal_fixture VALUES(?,zeroblob(12000))', [(i,) for i in range(32)])
    pressure = DATA.control / 'pressure'
    try:
        with pressure.open('xb') as stream:
            volume = os.statvfs(DATA.control)
            os.posix_fallocate(stream.fileno(),0,volume.f_bavail * volume.f_frsize - 16384)
        try:
            credentials(store)
        except QueueError as exc:
            assert exc.status == 507
        else:
            raise AssertionError('Control exhaustion did not block admission')
        try:
            with store.transaction():
                store.db.execute('UPDATE journal_fixture SET value=randomblob(12000)')
        except sqlite3.Error as exc:
            assert exc.sqlite_errorcode & 255 in (sqlite3.SQLITE_FULL,sqlite3.SQLITE_IOERR)
        else:
            raise AssertionError('Physical journal exhaustion did not prevent commit')
    finally:
        pressure.unlink(missing_ok=True)
        sync_directory(DATA.control)
    store.close()
    store = QueueStore(DATA)
    store.open()
    assert store.db.execute('SELECT count(*) FROM journal_fixture WHERE value=zeroblob(12000)').fetchone()[0] == 32
    store.close()
    print('PASS physical rollback-journal exhaustion, admission backpressure and recovery')


def clock_safety():
    start = time.time()
    wall, ticks = [start], [0.0]
    store = QueueStore(DATA, clock=lambda: wall[0], monotonic=lambda: ticks[0])
    store.open()
    owner, proof = credentials(store)
    earlier = store.now()
    wall[0] -= 2
    assert store.now() >= earlier
    wall[0] -= 6
    try:
        store.authorize(owner, proof)
    except QueueError as exc:
        assert exc.status == 503
    else:
        raise AssertionError('Material live clock rollback authorized an owner')
    expires = store.db.execute('SELECT expires FROM owners WHERE id=?', (owner,)).fetchone()[0]
    wall[0] = expires + 30
    store.sweep()
    try:
        store.authorize(owner, proof)
    except QueueError as exc:
        assert exc.status == 404
    else:
        raise AssertionError(('Clock forward jump did not expire owner',store.now(),expires,wall[0]))
    store.close()
    backwards = QueueStore(DATA, clock=lambda: start, monotonic=lambda: 0)
    try:
        backwards.open()
    except RuntimeError:
        pass
    else:
        raise AssertionError('Material restart clock rollback admitted the store')
    print('PASS monotonic deadline floor, live and restart rollback and forward expiry')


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
        store.db.execute("INSERT INTO attempts(job,number,generation,epoch,kind,lease_until,ended) VALUES(?,1,?,?,'convert',?,NULL)",
                         (job, generation, store.lifetime.epoch, store.now() + 30))
    workspace, output = store.reserve_execution_storage(job, generation, 1024 * 1024, 8192)
    attempt = Attempt.create(workspace, DATA.data / "objects" / op / "0", generation=generation)
    finished = attempt.start(store.lifetime, "app.retained_worker:run", 10,
                             arguments=("convert", "png", "jpg")).wait()
    assert finished.outcome is Outcome.SUCCESS
    target, limit = store.publication_target(job, output, generation)
    try:
        store.publication_target(job, output, generation)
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
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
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


def migration_recovery():
    from app.queue_storage import private_file
    with DATA.open(initialize=True) as identity:
        with Lifetime.open(DATA.control, identity=identity, initialize=True) as lifetime:
            database = DATA.control / 'queue.sqlite'
            os.close(private_file(database))
            with sqlite3.connect(database) as db:
                db.executescript(SCHEMA)
                db.execute(JOB_TRANSITION.replace("('running','failed','cancelled','expired')",
                                                  "('running','cancelled','expired')"))
                db.execute(f'PRAGMA application_id={APPLICATION_ID}')
                db.execute('PRAGMA user_version=1')
                db.execute('INSERT INTO queue_meta VALUES(1,?,?,?)',(identity,lifetime.epoch,int(time.time())))
                owner, proof = key(), bytes(32)
                db.execute('INSERT INTO owners VALUES(?,?,0)',(owner,int(time.time())+3600))
                db.execute('INSERT INTO credentials VALUES(?,?)',(owner,proof))
            lifetime.finish()
    child('crash','migration_before_commit','migrate')
    require_refused()
    with sqlite3.connect(database) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 1
    approve()
    store = QueueStore(DATA)
    store.open(recovery=True)
    assert store.db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
    store.authorize(owner,proof)
    store.close()
    print('PASS transactional v1 migration interruption, epoch gate and owner preservation')


def migration_v2_recovery():
    store = QueueStore(DATA)
    store.open(initialize=True)
    owner, proof = credentials(store)
    with store.transaction():
        store.db.execute("DROP TABLE mutations")
        store.db.execute("DROP TRIGGER job_transition")
        store.db.execute(JOB_TRANSITION.replace("('running','failed','cancelled','expired')",
                                                "('running','cancelled','expired')"))
        store.db.execute("PRAGMA user_version=2")
    store.close()
    child("crash", "batch_migration_before_commit", "migrate")
    require_refused()
    with sqlite3.connect(DATA.control / 'queue.sqlite') as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='mutations'").fetchone() is None
    approve()
    store = QueueStore(DATA)
    store.open(recovery=True)
    assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    store.authorize(owner, proof)
    store.close()
    print("PASS transactional v2 migration interruption and owner preservation")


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
        elif sys.argv[1] == 'migration':
            migration_recovery()
        elif sys.argv[1] == 'migration-v2':
            migration_v2_recovery()
        elif sys.argv[1] == 'batch':
            require_container_foreground()
            asyncio.run(batch_suite())
        elif sys.argv[1] == 'office-batch':
            require_container_foreground()
            asyncio.run(office_batch_suite())
        elif sys.argv[1] == 'media-batch':
            require_container_foreground()
            asyncio.run(media_batch_suite())
        elif sys.argv[1] == 'background':
            require_container_foreground()
            asyncio.run(background_suite())
            scheduler_fairness()
            journal_pressure()
            clock_safety()
        elif sys.argv[1] == 'execution-crash':
            require_container_foreground()
            asyncio.run(execution_crash(sys.argv[2], len(sys.argv) == 4))
        elif sys.argv[1] == 'execution-recover':
            execution_recover(sys.argv[2])
        else:
            crash(*sys.argv[2:])
    else:
        require_container_foreground()
        asyncio.run(api_suite())
        crash_matrix()
        publication_and_pressure()
        invalid_stores()
