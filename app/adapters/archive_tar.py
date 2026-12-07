"""A bounded USTAR/PAX reader with explicit member and end-record validation."""
from __future__ import annotations

import re
import tarfile

from .archive_streams import ArchiveLimit, CHUNK, MAX_METADATA
from ..archive_formats import TAR_MAGIC

BLOCK = 512
ZERO_BLOCK = bytes(BLOCK)
MAX_PAX = 4096
MAX_TAR_END = 21 * BLOCK


def tar_header(block: bytes) -> tarfile.TarInfo:
    if len(block) != BLOCK or block[257:265] not in TAR_MAGIC:
        raise ValueError("Unsupported TAR header")
    for field in (block[:100], block[157:257], block[345:500] if block[262] == 0 else b""):
        if any(field.partition(b"\0")[2]):
            raise ValueError("Ambiguous TAR path field")
    return tarfile.TarInfo.frombuf(block, "utf-8", "strict")


def exact(stream, size: int) -> bytes:
    value = stream.read(size)
    if len(value) != size:
        raise ValueError("Truncated archive data")
    return value


def tar_payload(stream, size: int):
    for offset in range(0, size, CHUNK):
        yield exact(stream, min(CHUNK, size - offset))


def padding(stream, size: int) -> int:
    length = -size % BLOCK
    if any(exact(stream, length)):
        raise ValueError("Invalid TAR padding")
    return length


def pax_path(raw: bytes) -> str | None:
    values = {}
    while raw:
        decimal, space, _ = raw.partition(b" ")
        if not space or not re.fullmatch(rb"[1-9][0-9]{0,3}", decimal):
            raise ValueError("Invalid PAX record length")
        length = int(decimal)
        prefix = len(decimal) + 1
        if not prefix < length <= len(raw) or raw[length - 1:length] != b"\n":
            raise ValueError("Invalid PAX record")
        key, sep, value = raw[prefix:length - 1].partition(b"=")
        if not sep or key in values:
            raise ValueError("Conflicting PAX records")
        if key != b"path" and (
            key not in {b"mtime", b"atime", b"ctime"}
            or not re.fullmatch(rb"-?[0-9]{1,19}(\.[0-9]{1,9})?", value)
        ):
            raise ValueError("Unsupported PAX metadata")
        values[key] = value
        raw = raw[length:]
    return values[b"path"].decode("utf-8") if b"path" in values else None


def tar_members(stream):
    metadata = 0
    while True:
        block = exact(stream, BLOCK)
        metadata += BLOCK
        if block == ZERO_BLOCK:
            if exact(stream, BLOCK) != ZERO_BLOCK:
                raise ValueError("Missing second TAR terminator")
            zeros = 2 * BLOCK
            while trailing := stream.read(CHUNK):
                zeros += len(trailing)
                if any(trailing) or zeros > MAX_TAR_END:
                    raise ValueError("Unexpected data after TAR terminator")
            if zeros % BLOCK:
                raise ValueError("Unaligned TAR termination")
            return

        info = tar_header(block)
        name = info.name
        if info.type == tarfile.XHDTYPE:
            if not 0 < info.size <= MAX_PAX:
                raise ArchiveLimit("PAX record exceeds its limit")
            path = pax_path(exact(stream, info.size))
            metadata += BLOCK + info.size + padding(stream, info.size)
            info = tar_header(exact(stream, BLOCK))
            name = info.name if path is None else path
        directory = info.type == tarfile.DIRTYPE
        if (info.type not in {tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE}
                or info.linkname or info.size < 0 or (directory and info.size)):
            raise ValueError("Unsupported TAR member type")
        if metadata > MAX_METADATA:
            raise ArchiveLimit("TAR metadata exceeds its limit")
        yield name, directory, info.size, info.mode, info.mtime, tar_payload(stream, info.size), None
        metadata += padding(stream, info.size)
