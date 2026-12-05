"""Opt-in queue API with owner-scoped intake, scheduling and downloads."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, Request
from python_multipart.exceptions import FormParserError
from starlette.formparsers import MultiPartException
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, Response

from .image_options import parse_options
from . import config
from .queue_download import retained_download
from .queue_runner import QueueRunner
from .queue_storage import QueueMounts, assert_regular, private_file, sync_directory
from .queue_store import MAX_OWNER_JOBS, PROOF, QueueError, QueueStore, proof_digest, sqlite_error
from .recovery_fence import _identifier
from .supervision import require_container_foreground
from .uploads import BoundedMultipart, DiskPart, UploadLimit, files_for, upload_name

PREFIX = "/api/queue"
COOKIE_PREFIX = "__Host-catq-"
KEY = re.compile(r"[A-Za-z0-9_-]{16,64}")
EDGE_ID = re.compile(r"[a-z0-9.-]{1,64}")
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
router = APIRouter(prefix=PREFIX, include_in_schema=False)
_transport_configured = False


def configure_transport() -> None:
    global _transport_configured
    _transport_configured = True


def result(body: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=HEADERS)


def header(request: Request, key: str) -> str:
    values = request.headers.getlist(key)
    if len(values) > 1:
        raise QueueError(400, "Ambiguous request header")
    return values[0] if values else ""


class QueueOrigin:
    def __init__(self, origin: str, proxies: str = ""):
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or "." not in url.hostname
                or url.username or url.password or url.path or url.query or url.fragment
                or not re.fullmatch(r"[a-z0-9][a-z0-9.-]+", url.hostname) or url.port == 0):
            raise RuntimeError("Use a dedicated HTTPS queue hostname")
        self.origin = origin
        self.host = url.netloc
        self.proxies = tuple(ipaddress.ip_address(peer.strip()) for peer in proxies.split(",") if peer.strip())

    def validate(self, request: Request) -> None:
        forwarded_host = header(request, "x-forwarded-host")
        forwarded_proto = header(request, "x-forwarded-proto")
        forwarded_for = header(request, "x-forwarded-for")
        if (request.scope.get("query_string") or header(request, "forwarded")
                or header(request, "x-forwarded-port") or header(request, "authorization")
                or header(request, "host") != self.host):
            raise QueueError(400, "Unexpected queue request authority")
        try:
            peer = ipaddress.ip_address(request.client.host) if request.client else None
        except ValueError:
            peer = None
        if peer in self.proxies:
            secure = forwarded_host == self.host and forwarded_proto == "https"
        else:
            secure = request.url.scheme == "https" and not forwarded_host and not forwarded_proto and not forwarded_for
        origin = header(request, "origin")
        site = header(request, "sec-fetch-site")
        if (not secure or origin and origin != self.origin
                or site and site not in {"same-origin", "none"}):
            raise QueueError(403, "Queue origin is not authorized")
        if request.method not in {"GET", "HEAD"} and (origin != self.origin or header(request, "x-queue-request") != "1"):
            raise QueueError(403, "Queue mutation requires a same-origin request")


def credentials(request: Request) -> dict[str, bytes]:
    raw = header(request, "cookie")
    if len(raw) > 8192:
        raise QueueError(431, "Queue cookie header exceeds limit")
    verified = {}
    for part in raw.split(";"):
        name, _, proof = part.strip().partition("=")
        if not name.startswith(COOKIE_PREFIX):
            continue
        owner = name[len(COOKIE_PREFIX):]
        if not _identifier(owner) or not PROOF.fullmatch(proof) or owner in verified:
            raise QueueError(400, "Ambiguous queue credentials")
        verified[owner] = proof_digest(owner, proof)
    return verified


def proof_for(request: Request, owner: str) -> bytes:
    proof = credentials(request).get(owner)
    if proof is None:
        raise QueueError(404, "Queue record unavailable")
    return proof


def mutation_key(request: Request, *, required: bool = True) -> str | None:
    key = header(request, "idempotency-key")
    if not key and not required:
        return None
    if not KEY.fullmatch(key):
        raise QueueError(400, "Supply a bounded Idempotency-Key header")
    return key


def status_response(request: Request, body: dict) -> Response:
    response = result(body)
    epoch = request.app.state.queue.lifetime.epoch.encode("ascii")
    etag = '"' + hashlib.sha256(epoch + b":" + response.body).hexdigest() + '"'
    if any(value.strip().removeprefix("W/") in (etag, "*")
           for value in header(request, "if-none-match").split(",")):
        return Response(status_code=304, headers=HEADERS | {"ETag": etag})
    response.headers["ETag"] = etag
    return response


def valid_selection(selection) -> bool:
    if isinstance(selection, dict):
        return (
            set(selection) == {"edge", "options"} and isinstance(selection["options"], dict)
            and len(json.dumps(selection["options"], separators=(",", ":"))) <= 256
            and isinstance(selection["edge"], str) and EDGE_ID.fullmatch(selection["edge"]) is not None
        )
    return isinstance(selection, str) and EDGE_ID.fullmatch(selection) is not None


async def batch_selections(request: Request) -> dict[str, str | dict]:
    if header(request, "content-type").partition(";")[0].strip().lower() != "application/json":
        raise QueueError(415, "Use a JSON job-to-edge selection")
    raw = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 4096:
                    raise QueueError(413, "Batch selection exceeds its size limit")
                raw.extend(chunk)

        def unique(entries):
            mapping = dict(entries)
            if len(entries) != len(mapping):
                raise ValueError("Duplicate selection")
            return mapping

        selections = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError, ClientDisconnect):
        raise QueueError(400, "Invalid job-to-edge selection") from None
    except TimeoutError:
        raise QueueError(408, "Batch selection timed out") from None
    if (not isinstance(selections, dict) or not 1 <= len(selections) <= MAX_OWNER_JOBS
            or any(not _identifier(job) or not valid_selection(selection) for job, selection in selections.items())):
        raise QueueError(400, "Supply a bounded map of job IDs to edge IDs")
    return selections


class HashingPart(DiskPart):
    def __init__(self, fd: int):
        super().__init__(fd)
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, data):
        size = super().write(data)
        self.digest.update(memoryview(data)[:size])
        self.size += size
        return size


class QueueMultipart(BoundedMultipart):
    def __init__(self, request: Request, parts: list[HashingPart], body_size: int):
        self.parts = parts
        self.body_size = body_size
        super().__init__(request, len(parts))
        self.max_fields = 0

    async def bounded_stream(self, request):
        received = 0
        async for data in super().bounded_stream(request):
            received += len(data)
            if received > self.body_size:
                raise UploadLimit("Upload exceeded its reservation")
            yield data
        if received != self.body_size:
            raise MultiPartException("Upload did not match its Content-Length")

    def on_headers_finished(self):
        super().on_headers_finished()
        if self._current_part.file is not None:
            self._current_part.file.file.close()  # Empty in-memory Starlette spool.
            self._current_part.file.file = self.parts[self._current_files - 1]


def open_parts(store: QueueStore, operation: str, count: int) -> list[HashingPart]:
    parts = []
    try:
        incoming = store.mounts.data / "incoming"
        folder = incoming / operation
        folder.mkdir(mode=0o700)
        sync_directory(incoming)
        for index in range(count):
            parts.append(HashingPart(private_file(folder / str(index))))
        store.fault("intake_opened")
        return parts
    except BaseException:
        close_parts(parts)
        raise


def close_parts(parts: list[HashingPart]) -> None:
    for part in parts:
        part.close()


def seal_parts(store: QueueStore, operation: str, parts: list[HashingPart], names: list[str]) -> list[tuple]:
    rows = []
    for part, name in zip(parts, names, strict=True):
        part.flush()
        assert_regular(part.fileno(), part.size)
        os.fchmod(part.fileno(), 0o400)
        os.fsync(part.fileno())
        rows.append((name, part.size, part.digest.hexdigest()))
        part.close()
    store.fault("inputs_synced")
    incoming = store.mounts.data / "incoming"
    objects = store.mounts.data / "objects"
    sync_directory(incoming / operation)
    if (objects / operation).exists():
        raise RuntimeError("Queue object group already exists")
    (incoming / operation).rename(objects / operation)
    store.fault("inputs_renamed")
    sync_directory(incoming)
    sync_directory(objects)
    store.fault("input_directories_synced")
    return rows


def clear_stale(response: Response, stale: list[str]) -> None:
    for owner in stale:
        response.delete_cookie(COOKIE_PREFIX + owner, secure=True, httponly=True, samesite="strict", path="/")


@router.post("/sessions")
async def create_session(request: Request):
    store = request.app.state.queue
    owners, stale = await store.call(store.browser_sessions, credentials(request))
    if len(owners) >= 4:
        response = result({"detail": "Reuse an existing queue session"}, 429)
    else:
        try:
            owner, proof, expires = await store.call(store.create_owner)
        except QueueError as exc:
            response = error_response(exc)
        else:
            response = result({"owner": owner, "expires": expires}, 201)
            response.set_cookie(COOKIE_PREFIX + owner, proof, secure=True, httponly=True, samesite="strict", path="/")
    clear_stale(response, stale)
    return response


@router.get("/sessions")
async def sessions(request: Request):
    store = request.app.state.queue
    owners, stale = await store.call(store.browser_sessions, credentials(request))
    response = result({"owners": owners})
    clear_stale(response, stale)
    return response


@router.post("/owners/{owner}/batches")
async def intake(request: Request, owner: str):
    store = request.app.state.queue
    proof = proof_for(request, owner)
    target = f"{PREFIX}/owners/{owner}/batches"
    key = mutation_key(request)
    sizes = (header(request, "x-file-count"), header(request, "content-length"))
    if any(not value or not value.isascii() or not value.isdecimal() or len(value) > 12 for value in sizes):
        raise QueueError(400, "Supply Content-Length and X-File-Count")
    count, size = map(int, sizes)
    if not 0 < size <= config.MAX_REQUEST_MB * config.MIB or not 0 < count <= 8:
        raise QueueError(413, "Queue upload exceeds request limits")
    if header(request, "content-type").partition(";")[0].strip().lower() != "multipart/form-data":
        raise QueueError(415, "Use a multipart file upload")
    op = None
    parts = []
    try:
        with anyio.CancelScope(shield=True):
            receipt = await store.call(store.reserve, owner, proof, target, key, count, size)
            if receipt["replayed"]:
                return result(receipt, 202 if receipt["status"] == "accepted" else 409)
            op = receipt["id"]
            parts = await anyio.to_thread.run_sync(open_parts, store, op, count)
        parser = QueueMultipart(request, parts, size)
        async with asyncio.timeout(config.UPLOAD_TIMEOUT_SECONDS):
            form = await parser.parse()
            if not parser.finished:
                raise MultiPartException("Incomplete upload")
            uploads = files_for(form, "files", count, count)
        names = [".".join(filter(None, upload_name(upload))) for upload in uploads]
        with anyio.CancelScope(shield=True):
            rows = await anyio.to_thread.run_sync(seal_parts, store, op, parts, names)
            batch = await store.call(store.accept, owner, proof, op, rows)
        request.app.state.queue_runner.notify()
        return result({"id": op, "status": "accepted", "batch": batch, "replayed": False}, 202)
    except UploadLimit as exc:
        raise QueueError(413, exc.message) from None
    except (FormParserError, MultiPartException, ClientDisconnect):
        raise QueueError(400, "Invalid or interrupted multipart upload") from None
    except TimeoutError:
        raise QueueError(408, "Queue upload timed out") from None
    finally:
        with anyio.CancelScope(shield=True):
            try:
                await anyio.to_thread.run_sync(close_parts, parts)
            finally:
                if op is not None:
                    await store.call(store.abort, op, critical=True)


@router.get("/owners/{owner}/operations")
async def operation_status(request: Request, owner: str):
    store = request.app.state.queue
    proof = proof_for(request, owner)
    key = mutation_key(request)
    method = header(request, "x-operation-method")
    kind = header(request, "x-operation-kind")
    target = header(request, "x-operation-target")
    base = f"{PREFIX}/owners/{owner}"
    if (method, kind, target) == ("POST", "intake", base + "/batches"):
        return result(await store.call(store.operation, owner, proof, target, key))
    selector = re.fullmatch(re.escape(base) + r"/(jobs|batches)/([a-f0-9]{32})", target)
    allowed = {"jobs": {("POST", "schedule"), ("POST", "retry"), ("POST", "cancel"), ("DELETE", "result")},
               "batches": {("POST", "schedule"), ("POST", "cancel")}}
    if selector is None or (method, kind) not in allowed[selector[1]]:
        raise QueueError(404, "Queue record unavailable")
    return result(await store.call(store.mutation, owner, proof, (method, kind, target), key))


@router.get("/owners/{owner}/batches/{batch}")
async def batch_status(request: Request, owner: str, batch: str):
    store = request.app.state.queue
    body = await store.call(store.batch, owner, proof_for(request, owner), batch)
    for job in body["jobs"]:
        request.app.state.queue_runner.decorate_status(job)
    return status_response(request, body)


@router.get('/owners/{owner}/batches')
async def list_batches(request: Request, owner: str):
    store = request.app.state.queue
    return status_response(request, {'batches': await store.call(store.batches, owner, proof_for(request, owner))})


@router.get('/owners/{owner}/batches/{batch}/preview')
async def preview(request: Request, owner: str, batch: str):
    store = request.app.state.queue
    return status_response(request, await store.call(store.preview, owner, proof_for(request, owner), batch))


@router.post('/owners/{owner}/batches/{batch}/schedule')
async def schedule_batch(request: Request, owner: str, batch: str):
    proof, key = proof_for(request, owner), mutation_key(request)
    selections = await batch_selections(request)
    store = request.app.state.queue
    receipt = await store.call(store.schedule_batch, owner, proof, batch, selections, key)
    request.app.state.queue_runner.notify()
    return result(receipt, 202)


@router.post('/owners/{owner}/batches/{batch}/cancel')
async def cancel_batch(request: Request, owner: str, batch: str):
    if header(request, "content-length") not in ("", "0") or header(request, "transfer-encoding"):
        raise QueueError(400, "Batch cancellation expects an empty request")
    store = request.app.state.queue
    receipt = await store.call(store.cancel_batch, owner, proof_for(request, owner), batch, mutation_key(request))
    request.app.state.queue_runner.notify()
    return result(receipt, 202)


@router.get('/owners/{owner}/jobs/{job}')
async def job_status(request: Request, owner: str, job: str):
    store = request.app.state.queue
    body = await store.call(store.job, owner, proof_for(request, owner), job)
    request.app.state.queue_runner.decorate_status(body)
    return status_response(request, body)


@router.post('/owners/{owner}/jobs/{job}/schedule')
@router.post('/owners/{owner}/jobs/{job}/retry')
async def schedule(request: Request, owner: str, job: str):
    store = request.app.state.queue
    retry = request.url.path.endswith('/retry')
    edge = header(request, 'x-conversion-edge')
    raw_options = header(request, 'x-conversion-options')
    if (not retry and not EDGE_ID.fullmatch(edge)) or (retry and (edge or raw_options)):
        raise QueueError(400, 'Supply one conversion edge when scheduling')
    try:
        options = parse_options(raw_options)
    except ValueError as exc:
        raise QueueError(400, str(exc)) from None
    dto = await store.call(store.schedule, owner, proof_for(request, owner), job, edge, retry,
                           mutation_key(request, required=False), options)
    request.app.state.queue_runner.notify()
    return result(dto, 202)


@router.get('/owners/{owner}/jobs/{job}/result')
async def stream_result(request: Request, owner: str, job: str):
    if request.headers.get('range') is not None:
        raise QueueError(416, 'Retained downloads are full-body only')
    return await retained_download(request.app.state.queue, owner, proof_for(request, owner), job)


@router.delete('/owners/{owner}/jobs/{job}/result', status_code=204)
async def delete_result(request: Request, owner: str, job: str):
    store = request.app.state.queue
    await store.call(store.delete_result, owner, proof_for(request, owner), job, mutation_key(request, required=False))
    request.app.state.queue_runner.notify()
    return Response(status_code=204, headers=HEADERS)


@router.post("/owners/{owner}/jobs/{job}/cancel", status_code=204)
async def cancel(request: Request, owner: str, job: str):
    store = request.app.state.queue
    await store.call(store.cancel, owner, proof_for(request, owner), job, mutation_key(request, required=False))
    request.app.state.queue_runner.notify()
    return Response(status_code=204, headers=HEADERS)


@router.delete("/owners/{owner}", status_code=204)
async def revoke(request: Request, owner: str):
    store = request.app.state.queue
    await store.call(store.revoke, owner, proof_for(request, owner))
    request.app.state.queue_runner.notify()
    response = Response(status_code=204, headers=HEADERS)
    response.delete_cookie(COOKIE_PREFIX + owner, secure=True, httponly=True, samesite="strict", path="/")
    return response


def error_response(error: QueueError) -> JSONResponse:
    response = result({"detail": str(error), **error.details}, error.status)
    if error.status in (429, 503):
        response.headers["Retry-After"] = "2"
    return response


class QueueBoundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        state = request.app.state
        queue = getattr(state, "queue", None)
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        browser_page = path == "/" and queue is not None
        if not browser_page and path != PREFIX and not path.startswith(PREFIX + "/"):
            if queue is not None:
                from .jobs import STAGED_PATHS, UPLOAD_PATHS
                if path in UPLOAD_PATHS or (scope["method"], path) in STAGED_PATHS:
                    await result({"detail": "Use a separate LAN converter for legacy execution"}, 503)(scope, receive, send)
                    return
            await self.app(scope, receive, send)
            return
        try:
            if queue is None:
                raise QueueError(404, "Queue record unavailable")
            if queue.lifetime.shutdown_requested:
                raise QueueError(503, 'Queue execution lifetime is unavailable')
            state.queue_origin.validate(request)
            await self.app(scope, receive, send)
        except QueueError as exc:
            await error_response(exc)(scope, receive, send)
        except sqlite3.Error as exc:
            error = sqlite_error(exc)
            await error_response(error)(scope, receive, send)


@asynccontextmanager
async def queue_lifespan(app):
    mode = os.getenv("QUEUE_MODE", "off")
    app.state.queue = None
    if mode == "off":
        yield
        return
    require_container_foreground()
    if not _transport_configured:
        raise RuntimeError("Queue mode requires its dedicated transport entry point")
    origin = QueueOrigin(os.environ["QUEUE_ORIGIN"], os.getenv("QUEUE_TRUSTED_PROXIES", ""))
    store = QueueStore(QueueMounts.configured(mode))
    try:
        await store.call(store.open, os.getenv("QUEUE_INITIALIZE") == "1", os.getenv("QUEUE_RECOVER") == "1")
        app.state.queue_origin = origin
        app.state.queue = store
        runner = app.state.queue_runner = QueueRunner(store)
        # Signal the runner before leaving lifespan. It waits for positive reaping.
        task = asyncio.create_task(runner.run())
        try:
            yield
        finally:
            runner.stopping = True
            runner.notify()
            with anyio.CancelScope(shield=True):
                await asyncio.shield(task)
    finally:
        app.state.queue = None
        with anyio.CancelScope(shield=True):
            if store.db is not None:
                await store.call(store.close, not store.lifetime.shutdown_requested, critical=True)
            await anyio.to_thread.run_sync(store.thread.shutdown)
