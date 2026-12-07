"""Read bounded, validated worker results without trusting a worker-owned pathname."""
from __future__ import annotations

import json
import os
import re
import stat
from urllib.parse import quote

import anyio
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from . import config
from .jobs import Job
from .adapters.identification import SIGNATURE_BYTES, media_signature
from .archive_formats import ARCHIVES, COMPRESSION_MAGIC, ZIP_MAGIC, tar_signature
from .image_formats import advanced_signature, heic_output_signature, tga_header
from .image_options import MAX_IMAGE_FRAMES
from .office_formats import OFFICE_FORMATS, office_signature
from .registry import INPUT_IDS, mime_types

CHUNK_BYTES = 128 * 1024
RESULT_NAME = re.compile(r"(?:output\.[a-z0-9]{2,5}|identification\.json)")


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


STATUSES = {"identified", "unknown", "unsupported", "ambiguous", "malformed", "encrypted", "unavailable"}
FLAG_FIELDS = {"animated", "default_image", "has_audio", "has_video", "linked_media"}
NUMBER_FIELDS = {"width", "height", "pages"}
TEXT_FIELDS = {"container", "limit"}
LIST_FIELDS = {"audio_codecs", "video_codecs"}
IDENTIFIER = re.compile(r"[a-zA-Z0-9_,.-]{1,64}")


def load_identification(job: Job) -> dict:
    fd, size = checked_fd(job, "identification.json", 65536)
    try:
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(65537)
        if len(raw) != size:
            raise ValueError("Worker result changed")
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"status", "format", "characteristics"}:
            raise ValueError("Malformed schema")
        status, kind, fields = data["status"], data["format"], data["characteristics"]
        if (status not in STATUSES or (kind is not None and kind not in INPUT_IDS)
                or (status == "identified" and kind is None) or not isinstance(fields, dict)):
            raise ValueError("Invalid identification fields")
        for key, value in fields.items():
            if key in FLAG_FIELDS and type(value) is bool:
                continue
            if key == "frames" and type(value) is int and 1 <= value <= MAX_IMAGE_FRAMES:
                continue
            if key in NUMBER_FIELDS and type(value) is int and 1 <= value <= max(config.MAX_IMAGE_PIXELS, config.MAX_PDF_PAGES):
                continue
            if key in TEXT_FIELDS and isinstance(value, str) and IDENTIFIER.fullmatch(value):
                continue
            if (key in LIST_FIELDS and isinstance(value, list) and len(value) <= 32
                    and all(isinstance(item, str) and IDENTIFIER.fullmatch(item) for item in value)):
                continue
            raise ValueError("Unexpected characteristics")
        return data
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(503, "Invalid identification worker result") from None


def matches_output(head: bytes, kind: str) -> bool:
    # Only a coarse, bounded signature check in the HTTP process. Decoders stay
    # inside the worker, where fuller output checks already run.
    magics = {
        "png": (b"\x89PNG\r\n\x1a\n",), "jpg": (b"\xff\xd8\xff",), "gif": (b"GIF87a", b"GIF89a"),
        "bmp": (b"BM",), "tiff": (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"),
        "flac": (b"fLaC",), "ogg": (b"OggS",), "mkv": (b"\x1a\x45\xdf\xa3",),
        "webm": (b"\x1a\x45\xdf\xa3",), "zip": ZIP_MAGIC, "pdf": (b"%PDF-",),
    }
    if kind == "tar":
        return tar_signature(head)
    if kind in ARCHIVES and (codec := ARCHIVES[kind].codec):
        return head.startswith(COMPRESSION_MAGIC[codec])
    if kind in {"aiff", "ac3", "wma", "asf", "mpeg", "ts", "3gp", "flv"}:
        try:
            match = media_signature(head)
        except ValueError:
            return False
        return bool(match and match[0] == ("asf" if kind == "wma" else kind))
    if kind in OFFICE_FORMATS:
        return office_signature(head, kind)
    if kind == "pcx":
        return len(head) >= 4 and head[:4] == b"\x0a\x05\x01\x08"
    if kind == "tga":
        return tga_header(head)
    if advanced_signature(head) == kind:
        return True
    if kind in magics:
        return head.startswith(magics[kind])
    if kind == "heic":
        return heic_output_signature(head)
    if kind in {"mp4", "mov", "m4a"}:
        return head[4:8] == b"ftyp"
    if kind in {"wav", "webp", "avi"}:
        return head.startswith((b"RIFF", b"RF64", b"BW64") if kind == "wav" else b"RIFF") and head[8:12] == {"wav": b"WAVE", "webp": b"WEBP", "avi": b"AVI "}[kind]
    if kind in {"mp3", "aac"}:
        return head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 255 and head[1] & 224 == 224)
    return False


def download_mime(kind: str) -> str:
    return mime_types(kind)[0] if kind == "heic" or kind in OFFICE_FORMATS or (kind in ARCHIVES and kind != "zip") else "application/octet-stream"


class Download(StreamingResponse):
    def __init__(self, fd: int, size: int, headers: dict[str, str], kind: str):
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
                         media_type=download_mime(kind))

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            os.close(self.fd)


def download(job: Job, kind: str, filename: str, headers: dict[str, str]) -> Download:
    fd, size = checked_fd(job, f"output.{kind}", config.MAX_OUTPUT_MB * config.MIB)
    try:
        if not matches_output(os.pread(fd, SIGNATURE_BYTES, 0), kind):
            raise HTTPException(503, "Conversion result does not match its output format")
        quoted = quote(filename)
        disposition = f"attachment; filename*=UTF-8''{quoted}" if quoted != filename else f'attachment; filename="{filename}"'
        return Download(fd, size, {**headers, "Content-Disposition": disposition, "X-Content-Type-Options": "nosniff"}, kind)
    except BaseException:
        os.close(fd)
        raise
