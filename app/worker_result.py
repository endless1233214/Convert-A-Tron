"""Read bounded, validated worker results without trusting a worker-owned pathname."""
from __future__ import annotations

import os
import re
import stat
from urllib.parse import quote

import anyio
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from . import config
from .jobs import Job

CHUNK_BYTES = 128 * 1024
RESULT_NAME = re.compile(r"(?:output\.[a-z0-9]{2,5})")


def checked_fd(job: Job, name: str, limit: int) -> tuple[int, int]:
    if not RESULT_NAME.fullmatch(name):
        raise HTTPException(503, "Invalid result name")
    fd = None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=job.lock)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or not 0 < info.st_size <= limit):
            raise ValueError("Unexpected result identity or length")
        return fd, info.st_size
    except (OSError, ValueError):
        if fd is not None:
            os.close(fd)
        raise HTTPException(503, "Invalid conversion worker result") from None


class Download(StreamingResponse):
    def __init__(self, fd: int, size: int, headers: dict[str, str]):
        self.fd = fd

        async def content():
            remaining = size
            while remaining:
                data = await anyio.to_thread.run_sync(os.read, fd, min(CHUNK_BYTES, remaining))
                if not data:
                    raise OSError("Conversion output ended early")
                remaining -= len(data)
                yield data

        super().__init__(content(), headers={**headers, "Content-Length": str(size)},
                         media_type="application/octet-stream")

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            os.close(self.fd)


def download(job: Job, kind: str, filename: str, headers: dict[str, str]) -> Download:
    fd, size = checked_fd(job, f"output.{kind}", config.MAX_OUTPUT_MB * config.MIB)
    try:
        quoted = quote(filename)
        disposition = f"attachment; filename*=UTF-8''{quoted}" if quoted != filename else f'attachment; filename="{filename}"'
        return Download(fd, size, {**headers, "Content-Disposition": disposition, "X-Content-Type-Options": "nosniff"})
    except BaseException:
        os.close(fd)
        raise
