"""Bounded incremental decoders shared by archive intake and conversion."""
from __future__ import annotations

import bz2
import gzip
import io
import lzma
import zlib

from ..config import MIB

CHUNK = 64 * 1024
MAX_EXPANDED = 256 * MIB
MAX_MEMBER = 128 * MIB
MAX_METADATA = 4 * MIB
MAX_RATIO = 2048
RATIO_ALLOWANCE = 8 * MIB


def expansion_limit(stored: int, maximum: int) -> int:
    return min(maximum, RATIO_ALLOWANCE + stored * MAX_RATIO)


class ArchiveLimit(ValueError):
    pass


class DecodedReader(io.RawIOBase):
    """Expose one validated stream, requesting bounded output from each codec."""

    def __init__(self, source, codec: str, stored: int, expanded: int, *, input_limit: int | None = None):
        super().__init__()
        self.source = source
        self.stored = stored
        self.expanded = expanded
        self.input_limit = stored if input_limit is None else input_limit
        self.pending = b""
        self.finished = False
        if codec in {"gz", "deflate"}:
            self.decoder = zlib.decompressobj(31 if codec == "gz" else -15)
            self.zlib = True
        elif codec == "bz2":
            self.decoder = bz2.BZ2Decompressor()
            self.zlib = False
        elif codec == "xz":
            self.decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=64 * MIB)
            self.zlib = False
        else:
            raise ValueError("Unexpected codec")
        self.codec = codec

    def readable(self):
        return True

    def readinto(self, target):
        if self.finished or not len(target):
            return 0
        limit = min(len(target), CHUNK, self.expanded + 1)
        while True:
            needs_input = not self.pending if self.zlib else self.decoder.needs_input
            if needs_input and self.stored:
                if not self.input_limit:
                    raise ArchiveLimit("Compressed identification limit exceeded")
                raw = self.source.read(min(CHUNK, self.stored, self.input_limit))
                if not raw:
                    raise ValueError("Truncated compressed data")
                self.stored -= len(raw)
                self.input_limit -= len(raw)
            else:
                raw = self.pending
            # With zlib an empty call can drain the last buffered output.
            data = self.decoder.decompress(raw, limit)
            self.pending = self.decoder.unconsumed_tail if self.zlib else b""
            if self.decoder.eof:
                if self.stored or self.decoder.unused_data:
                    raise ValueError("Data follows the compressed stream")
                if self.codec == "xz" and self.decoder.check not in {lzma.CHECK_CRC32, lzma.CHECK_CRC64, lzma.CHECK_SHA256}:
                    raise ValueError("XZ integrity check is required")
                self.finished = True
            if len(data) > self.expanded:
                raise ArchiveLimit("Expanded byte limit exceeded")
            self.expanded -= len(data)
            if data or self.finished:
                target[:len(data)] = data
                return len(data)
            if not raw and needs_input:
                raise ValueError("Compressed stream did not terminate")


def compressed_writer(file, codec: str, level: int):
    if codec == "gz":
        return gzip.GzipFile(filename="", mode="wb", fileobj=file, compresslevel=level, mtime=0)
    if codec == "bz2":
        return bz2.BZ2File(file, "w", compresslevel=level)
    if codec == "xz":
        return lzma.LZMAFile(file, "w", format=lzma.FORMAT_XZ, preset=level)
    raise ValueError("Unexpected codec")
