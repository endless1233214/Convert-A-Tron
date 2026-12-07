"""Authorize, verify and stream one committed result by its pinned descriptor."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import os
from pathlib import Path
from urllib.parse import quote

import anyio
from starlette.requests import ClientDisconnect
from starlette.responses import Response, StreamingResponse

from .queue_storage import assert_regular
from .queue_store import QueueError
from .archive_formats import output_suffix, split_compound_suffix
from .worker_result import CHUNK_BYTES, SIGNATURE_BYTES, download_mime, matches_output

IDLE_SECONDS = 15
logger = logging.getLogger(__name__)


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def open_result(path: Path, size: int, digest: str, format_id: str):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = assert_regular(fd, size)
        if not matches_output(os.pread(fd, SIGNATURE_BYTES, 0), format_id):
            raise ValueError('Unexpected retained format')
        with os.fdopen(os.dup(fd), 'rb') as stream:
            fingerprint = hashlib.file_digest(stream, 'sha256').hexdigest()
        if (fingerprint != digest or identity(before) != identity(os.fstat(fd))
                or identity(before) != identity(path.stat(follow_symlinks=False))):
            raise ValueError('Unexpected retained identity')
        os.lseek(fd, 0, os.SEEK_SET)
        return fd, identity(before)
    except BaseException:
        os.close(fd)
        raise


def read_checked(fd: int, limit: int, initial):
    data = os.read(fd, limit)
    if not data or identity(os.fstat(fd)) != initial:
        raise OSError('Retained result changed during transfer')
    return data


class QueueDownload(StreamingResponse):
    def __init__(self, store, pin, fd, initial, deadline):
        self.store = store
        self.pin = pin
        self.fd = fd
        self.deadline = deadline
        self.initial = initial
        original, compound = split_compound_suffix(pin['name'])
        stem = original if compound else original.rpartition('.')[0] or original or 'result'
        quoted = quote(f"{stem}.{output_suffix(pin['output'])}", safe='')
        super().__init__(self.chunks(), media_type=download_mime(pin['output']), headers={
            'Content-Length': str(pin['bytes']), 'Cache-Control': 'no-store',
            'Content-Disposition': f"attachment; filename*=UTF-8''{quoted}",
            'X-Content-Type-Options': 'nosniff', 'Accept-Ranges': 'none',
        })

    async def chunks(self):
        remaining = self.pin['bytes']
        while remaining:
            data = await anyio.to_thread.run_sync(read_checked, self.fd, min(remaining, CHUNK_BYTES), self.initial)
            remaining -= len(data)
            yield data

    async def __call__(self, scope, receive, send):
        async def bounded_send(message):
            with anyio.fail_after(IDLE_SECONDS):
                await send(message)

        try:
            if self.pin['revoked'].is_set():
                await Response(status_code=404, headers={'Cache-Control': 'no-store'})(scope, receive, send)
                return
            with anyio.move_on_after(self.deadline):
                async with anyio.create_task_group() as tasks:
                    async def revoke_watch():
                        while not self.pin['revoked'].is_set():
                            await anyio.sleep(0.1)
                        tasks.cancel_scope.cancel()
                    tasks.start_soon(revoke_watch)
                    try:
                        if not self.pin['revoked'].is_set():
                            await super().__call__(scope, receive, bounded_send)
                    finally:
                        tasks.cancel_scope.cancel()
        except* (TimeoutError, ClientDisconnect, OSError):
            pass
        finally:
            os.close(self.fd)
            with anyio.CancelScope(shield=True):
                try:
                    await self.store.call(self.store.release_pin, self.pin['token'], critical=True)
                except (OSError, sqlite3.Error):
                    logger.warning('Retained result cleanup deferred with its durable liability')


async def retained_download(store, owner: str, proof: bytes, job: str):
    fd = None
    pin = None
    with anyio.CancelScope(shield=True):
        try:
            pin = await store.call(store.acquire_pin, owner, proof, job)
            try:
                fd, initial = await anyio.to_thread.run_sync(open_result, store.mounts.data / 'results' / pin['object_key'],
                                                             pin['bytes'], pin['digest'], pin['output'])
            except (OSError, RuntimeError, ValueError):
                raise QueueError(409, 'Retained result failed integrity validation') from None
            deadline = await store.call(store.authorize_pin, owner, proof, job, pin['token'])
            return QueueDownload(store, pin, fd, initial, deadline)
        except BaseException:
            if fd is not None:
                os.close(fd)
            if pin is not None:
                await store.call(store.release_pin, pin['token'], critical=True)
            raise
