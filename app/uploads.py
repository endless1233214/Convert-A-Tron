from __future__ import annotations

import asyncio
import re
import shutil
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from fastapi import HTTPException, Request
from python_multipart.exceptions import FormParserError
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from . import config
from .jobs import Job


class UploadLimit(MultiPartException):
    pass


class BoundedMultipart(MultiPartParser):
    def __init__(self, request: Request, max_files: int):
        super().__init__(request.headers, self.bounded_stream(request), max_files=max_files,
                         max_fields=1, max_part_size=256)
        self.file_bytes = 0
        self.header_bytes = 0
        self.finished = False

    @staticmethod
    async def bounded_stream(request: Request):
        limit = config.MAX_REQUEST_MB * config.MIB
        length = request.headers.get("content-length")
        if length is not None:
            if not length.isascii() or not length.isdecimal() or len(length) > 20:
                raise MultiPartException("Invalid Content-Length")
            if int(length) > limit:
                raise UploadLimit("Request exceeds the aggregate size limit")
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit:
                raise UploadLimit("Request exceeds the aggregate size limit")
            yield chunk

    def on_part_begin(self):
        super().on_part_begin()
        self.file_bytes = 0
        self.header_bytes = 0

    def count_header_bytes(self, count: int) -> None:
        self.header_bytes += count
        if self.header_bytes > 8192:
            raise UploadLimit("Multipart part headers exceed the size limit")

    def on_header_field(self, data, start, end):
        self.count_header_bytes(end - start)
        super().on_header_field(data, start, end)

    def on_header_value(self, data, start, end):
        self.count_header_bytes(end - start)
        super().on_header_value(data, start, end)

    def on_part_data(self, data, start, end):
        if self._current_part.file is not None:
            self.file_bytes += end - start
            if self.file_bytes > config.MAX_UPLOAD_MB * config.MIB:
                raise UploadLimit("File exceeds the per-file size limit")
        super().on_part_data(data, start, end)

    def on_end(self):
        self.finished = True
        super().on_end()

    def close_spools(self) -> None:
        # Starlette 1.10 exposes this list to its parser error path. Keeping
        # it here also covers cancellation, disconnects and parser exceptions.
        for spool in self._files_to_close_on_error:
            spool.close()


@asynccontextmanager
async def parse_upload(request: Request, max_files: int) -> AsyncIterator[FormData]:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "multipart/form-data":
        raise HTTPException(415, "Use a multipart file upload")
    parser = BoundedMultipart(request, max_files)
    try:
        try:
            async with asyncio.timeout(config.UPLOAD_TIMEOUT_SECONDS):
                form = await parser.parse()
            if not parser.finished:
                raise MultiPartException("Incomplete multipart request")
        except UploadLimit as exc:
            raise HTTPException(413, exc.message) from None
        except (FormParserError, MultiPartException):
            raise HTTPException(400, "Invalid multipart upload or too many files") from None
        except TimeoutError:
            raise HTTPException(408, "Upload timed out") from None
        except ClientDisconnect:
            raise HTTPException(400, "Upload interrupted") from None
        yield form
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(parser.close_spools)


def files_for(form: FormData, name: str, minimum: int, maximum: int,
              *, output_field: bool = False) -> list[UploadFile]:
    allowed = {name, "output_format"} if output_field else {name}
    values = form.getlist(name)
    if set(form) - allowed or not minimum <= len(values) <= maximum:
        raise HTTPException(400, "Unexpected upload fields or file count")
    if not all(isinstance(value, UploadFile) for value in values):
        raise HTTPException(400, "Expected uploaded files")
    if any(not value.size for value in values):
        raise HTTPException(400, "Uploaded files must not be empty")
    return values


def upload_name(upload: UploadFile) -> tuple[str, str]:
    name = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, extension = name.rpartition(".")
    if not dot or not re.fullmatch(r"[a-zA-Z0-9]{1,12}", extension):
        raise HTTPException(400, "File extension is missing or unsupported")
    safe_stem = unicodedata.normalize("NFKC", stem)
    safe_stem = re.sub(r"[^\w .-]", "_", safe_stem).strip(" .")[:80] or "converted"
    return safe_stem, extension.lower()


async def stage_uploads(request: Request, uploads: list[UploadFile], extensions: list[str]) -> Job:
    # No cancellation checkpoint between creating the job and registering it.
    with anyio.CancelScope(shield=True):
        job = await anyio.to_thread.run_sync(Job.create)
        request.state.conversion_job = job
    for index, (upload, extension) in enumerate(zip(uploads, extensions, strict=True)):
        target = job.path / f"input-{index}.{extension}"
        await anyio.to_thread.run_sync(copy_upload, upload, target)
    return job


def copy_upload(upload: UploadFile, target: Path) -> None:
    with target.open("xb") as destination:
        shutil.copyfileobj(upload.file, destination, length=config.MIB)
