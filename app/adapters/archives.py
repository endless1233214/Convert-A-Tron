"""Stream regular members between archive formats and validate the result."""
from __future__ import annotations

import hashlib
import io
import re
import tarfile
import unicodedata
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from itertools import accumulate

from .archive_streams import (CHUNK, MAX_EXPANDED, MAX_MEMBER, MAX_METADATA, ArchiveLimit,
                              DecodedReader, compressed_writer, expansion_limit)
from .archive_tar import BLOCK, MAX_TAR_END, exact, tar_header, tar_members
from .archive_zip import MAX_ZIP_ENTRIES, zip_directory, zip_members, zip_payload
from .. import config
from ..archive_formats import ARCHIVES, TAR_BY_CODEC, compression_signature, tar_signature

PROBE_BYTES = 2 * config.MIB
FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
PORTABLE_NAME = re.compile(r'[^<>:"/\\|?*\x00-\x1f\x7f-\x9f]+')
DEVICE_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.IGNORECASE)


def check_gzip_header(file) -> None:
    header = exact(file, 10)
    flags = header[3]
    budget = 4096 - len(header)
    if flags & 4:
        size = int.from_bytes(exact(file, 2), "little")
        budget -= size + 2
        if budget < 0:
            raise ArchiveLimit("GZIP metadata exceeds its limit")
        exact(file, size)
    for flag in (8, 16):
        if flags & flag:
            while budget > 0:
                budget -= 1
                if exact(file, 1) == b"\0":
                    break
            else:
                raise ArchiveLimit("GZIP metadata exceeds its limit")
    if flags & 2 and budget < 2:
        raise ArchiveLimit("GZIP metadata exceeds its limit")
    file.seek(0)


def archive_kind(path, head: bytes) -> str | None:
    if tar_signature(head):
        if any(head[:BLOCK]):
            tar_header(head[:BLOCK])
        return "tar"
    if codec := compression_signature(head):
        length = path.stat().st_size
        with path.open("rb") as source:
            if codec == "gz":
                check_gzip_header(source)
            with io.BufferedReader(DecodedReader(source, codec, length, MAX_EXPANDED,
                                                 input_limit=PROBE_BYTES), buffer_size=2 * BLOCK) as reader:
                prefix = reader.read(2 * BLOCK)
                if not tar_signature(prefix):
                    return codec
                if any(prefix[:BLOCK]):
                    tar_header(prefix[:BLOCK])
                    return TAR_BY_CODEC[codec]
                # An empty TAR consists entirely of zero blocks, including its terminator.
                trailing = reader.read(MAX_TAR_END - 2 * BLOCK + 1)
                if len(trailing) % BLOCK or any(trailing):
                    return codec
                return TAR_BY_CODEC[codec]
    return None


class MemberNames:
    def __init__(self):
        self.paths = {}
        self.members = set()

    def add(self, name: str, directory: bool) -> str:
        name = name.removesuffix("/") if directory else name
        if len(name.encode("utf-8")) > 1024:
            raise ArchiveLimit("Archive name exceeds its limit")
        parts = name.split("/")
        if len(parts) > 32 or any(
            not PORTABLE_NAME.fullmatch(part) or part.endswith((".", " ")) or part in {".", ".."}
            or DEVICE_NAME.fullmatch(part.partition(".")[0].rstrip(" "))
            or len(part.encode("utf-8")) > 255
            for part in parts
        ):
            raise ValueError("Unsafe archive member path")
        prefixes = list(accumulate(parts, lambda parent, leaf: parent + "/" + leaf))
        for index, prefix in enumerate(prefixes):
            key = unicodedata.normalize("NFC", prefix.casefold())
            is_directory = index < len(parts) - 1 or directory
            if self.paths.setdefault(key, (prefix, is_directory)) != (prefix, is_directory):
                raise ValueError("Conflicting archive member path")
        if name in self.members:
            raise ValueError("Duplicate archive member")
        self.members.add(name)
        if len(self.members) > MAX_ZIP_ENTRIES:
            raise ArchiveLimit("Archive has too many members")
        return name


def inspect_zip(path, archive, directory: tuple[int, int, int]):
    members = zip_members(path, archive, directory)
    names = MemberNames()
    expanded = 0
    for member in members:
        names.add(member.name, member.directory)
        expanded += member.size
    if expanded > expansion_limit(path.stat().st_size, MAX_EXPANDED):
        raise ArchiveLimit("ZIP expansion exceeds its limit")
    return members


def read_zip(path):
    directory = zip_directory(path)
    with zipfile.ZipFile(path) as archive, path.open("rb") as raw:
        for member in inspect_zip(path, archive, directory):
            with zip_payload(raw, member) as content:
                yield (member.name, member.directory, member.size, member.mode,
                       member.mtime, content, member.checksum)


@contextmanager
def archive_reader(path, kind):
    if kind == "zip":
        with ExitStack() as stack:
            members = read_zip(path)
            stack.callback(members.close)
            yield members
        return
    spec = ARCHIVES[kind]
    with ExitStack() as stack:
        raw = stack.enter_context(path.open("rb"))
        stream = raw
        if spec.codec:
            if spec.codec == "gz":
                check_gzip_header(raw)
            length = path.stat().st_size
            limit = expansion_limit(length, MAX_EXPANDED + (0 if spec.stream else MAX_METADATA))
            stream = stack.enter_context(io.BufferedReader(DecodedReader(raw, spec.codec, length, limit)))
        if spec.stream:
            yield iter(lambda: stream.read(CHUNK), b"")
        else:
            yield tar_members(stream)


@contextmanager
def output_writer(file, kind, options):
    level = options.get("compression_level", 6)
    with ExitStack() as stack:
        if kind == "zip":
            method = zipfile.ZIP_STORED if options.get("compression_method") == "store" else zipfile.ZIP_DEFLATED
            archive = stack.enter_context(zipfile.ZipFile(file, "w", compression=method, compresslevel=level,
                                                        allowZip64=False, strict_timestamps=True))

            @contextmanager
            def member(name, directory, size):
                info = zipfile.ZipInfo(name + "/" if directory else name, FIXED_ZIP_TIME)
                info.create_system = 3
                info.external_attr = (0o40755 << 16) | 0x10 if directory else 0o100644 << 16
                info.compress_type = zipfile.ZIP_STORED if directory else method
                if hasattr(info, "compress_level"):
                    info.compress_level = level
                else:
                    info._compresslevel = level  # CPython 3.12 has no public per-entry attribute.
                info.file_size = size
                with archive.open(info, "w") as sink:
                    yield sink

            yield member
            return

        spec = ARCHIVES[kind]
        stream = stack.enter_context(compressed_writer(file, spec.codec, level)) if spec.codec else file
        if spec.stream:
            yield stream
            return

        @contextmanager
        def member(name, directory, size):
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE if directory else tarfile.REGTYPE
            info.mode = 0o755 if directory else 0o644
            info.size = size
            stream.write(info.tobuf(format=tarfile.PAX_FORMAT, encoding="utf-8", errors="strict"))
            yield stream
            stream.write(bytes(-size % BLOCK))

        yield member
        stream.write(bytes(2 * BLOCK))


@dataclass(frozen=True)
class Entry:
    directory: bool
    size: int
    digest: str
    mode: int
    mtime: int | tuple


def payload(chunks, limit: int, *, sink=None, checksum=None) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = crc = 0
    for chunk in chunks:
        total += len(chunk)
        if total > limit:
            raise ArchiveLimit("Actual member length exceeds its limit")
        if checksum is not None:
            crc = zlib.crc32(chunk, crc)
        digest.update(chunk)
        if sink is not None:
            sink.write(chunk)
    if checksum is not None and crc != checksum:
        raise ValueError("ZIP payload checksum mismatch")
    return total, digest.hexdigest()


def manifest(path, kind, *, writer=None, target=None):
    spec = ARCHIVES[kind]
    with archive_reader(path, kind) as members:
        if spec.stream:
            return payload(members, MAX_EXPANDED, sink=writer)
        names = MemberNames()
        entries = {}
        total = 0
        for name, directory, size, mode, mtime, chunks, crc in members:
            name = names.add(name, directory)
            if size > min(MAX_MEMBER, MAX_EXPANDED - total):
                raise ArchiveLimit("Declared member length exceeds its limit")
            with ExitStack() as stack:
                sink = stack.enter_context(writer(name, directory, size)) if writer is not None else None
                actual, digest = payload(chunks, size, sink=sink, checksum=crc)
                if actual != size:
                    raise ValueError("Archive member length mismatch")
            total += actual
            if writer is not None:
                mode = 0o755 if directory else 0o644
                mtime = FIXED_ZIP_TIME if target == "zip" else 0
            entries[name] = Entry(directory, actual, digest, mode, mtime)
        return total, entries


def convert(source, destination, source_kind, target_kind, *, options):
    output = destination.open("xb")
    try:
        with output, output_writer(output, target_kind, options) as writer:
            expected = manifest(source, source_kind, writer=writer, target=target_kind)
        if not 0 < destination.stat().st_size <= config.MAX_OUTPUT_MB * config.MIB:
            raise ArchiveLimit("Output archive exceeds its limit")
        if manifest(destination, target_kind) != expected:
            raise ValueError("Output archive does not match its input manifest")
    except Exception:
        destination.unlink(missing_ok=True)
        raise
