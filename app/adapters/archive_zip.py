"""Read the bounded ZIP directory and verify each local entry, without extraction."""
from __future__ import annotations

import io
import stat
import struct
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass

from .archive_streams import CHUNK, MAX_MEMBER, MAX_METADATA, ArchiveLimit, DecodedReader, expansion_limit
from ..config import MIB

MAX_ZIP_ENTRIES = 2048
MAX_ZIP_DIRECTORY = 2 * MIB
MAX_EXTRA = 4096
ZIP_METHODS = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
SAFE_EXTRA = {0x000a, 0x5455, 0x5855, 0x7855, 0x7875}
LOCAL = struct.Struct("<4s5H3I2H")


def zip_directory(path) -> tuple[int, int, int]:
    size = path.stat().st_size
    with path.open("rb") as file:
        file.seek(max(0, size - 65557))
        tail = file.read(65557)
    index = tail.rfind(b"PK\x05\x06")
    if index < 0 or len(tail) - index < 22:
        raise ValueError("Missing ZIP directory")
    _, disk, directory_disk, disk_count, count, length, offset, comment = struct.unpack_from("<4s4H2IH", tail, index)
    if (disk or directory_disk or disk_count != count or count > MAX_ZIP_ENTRIES
            or length > MAX_ZIP_DIRECTORY or offset + length != size - len(tail) + index
            or index + 22 + comment != len(tail)):
        raise ValueError("ZIP directory exceeds supported bounds")
    return count, offset, length


def check_extra(extra: bytes) -> None:
    if len(extra) > MAX_EXTRA:
        raise ArchiveLimit("ZIP extra fields exceed their limit")
    seen = set()
    cursor = 0
    while cursor < len(extra):
        if len(extra) - cursor < 4:
            raise ValueError("Invalid ZIP extra field")
        tag, length = struct.unpack_from("<HH", extra, cursor)
        cursor += 4 + length
        if tag not in SAFE_EXTRA or tag in seen or cursor > len(extra):
            raise ValueError("Unsupported ZIP extra field")
        seen.add(tag)


@dataclass(frozen=True)
class ZipMember:
    name: str
    directory: bool
    size: int
    mode: int
    mtime: tuple
    offset: int
    compressed: int
    method: int
    checksum: int


def zip_members(path, archive: zipfile.ZipFile, directory: tuple[int, int, int]) -> list[ZipMember]:
    count, start, central_size = directory
    entries = sorted(archive.infolist(), key=lambda item: item.header_offset)
    if len(entries) != count or archive.start_dir != start:
        raise ValueError("Ambiguous ZIP directory")
    members = []
    consumed_directory = local_metadata = 0
    with path.open("rb") as source:
        for index, entry in enumerate(entries):
            if entry.header_offset != source.tell() or entry.volume or entry.flag_bits & ~0x080E:
                raise ValueError("Unsupported ZIP flags or layout")
            if entry.compress_type not in ZIP_METHODS:
                raise ValueError("Unsupported ZIP method")
            name = entry.orig_filename
            raw_name = name.encode("utf-8" if entry.flag_bits & 0x800 else "cp437")
            if not 1 <= len(raw_name) <= 1025 or len(entry.comment) > MAX_EXTRA:
                raise ArchiveLimit("ZIP entry metadata exceeds its limit")
            check_extra(entry.extra)
            consumed_directory += 46 + len(raw_name) + len(entry.extra) + len(entry.comment)
            magic, _, flags, method, _, _, crc, compressed, size, name_size, extra_size = LOCAL.unpack(source.read(LOCAL.size))
            if (magic != b"PK\x03\x04" or flags != entry.flag_bits or method != entry.compress_type
                    or name_size != len(raw_name) or source.read(name_size) != raw_name or extra_size > MAX_EXTRA):
                raise ValueError("ZIP local and central headers disagree")
            extra = source.read(extra_size)
            if len(extra) != extra_size:
                raise ValueError("Truncated ZIP extra field")
            check_extra(extra)
            local_metadata += LOCAL.size + name_size + extra_size
            if local_metadata > MAX_METADATA:
                raise ArchiveLimit("ZIP local headers exceed their aggregate limit")
            declared = (entry.CRC, entry.compress_size, entry.file_size)
            descriptor = flags & 8
            if (crc, compressed, size) not in ((0, 0, 0), declared) or (not descriptor and (crc, compressed, size) != declared):
                raise ValueError("Conflicting ZIP lengths")
            data_offset = source.tell()
            end = data_offset + entry.compress_size
            next_offset = entries[index + 1].header_offset if index + 1 < count else start
            if end > next_offset:
                raise ValueError("Overlapping ZIP members")
            source.seek(end)
            if descriptor:
                descriptor_size = next_offset - end
                if descriptor_size == 16 and source.read(4) == b"PK\x07\x08":
                    descriptor_size -= 4
                if descriptor_size != 12 or struct.unpack("<III", source.read(12)) != declared:
                    raise ValueError("Invalid ZIP data descriptor")
            if source.tell() != next_offset:
                raise ValueError("Unexpected data between ZIP members")

            mode = entry.external_attr >> 16
            file_type = stat.S_IFMT(mode)
            directory_entry = name.endswith("/")
            if (file_type not in (0, stat.S_IFDIR if directory_entry else stat.S_IFREG)
                    or (entry.external_attr & 0xFFFF & ~0x37)
                    or (entry.external_attr & 0x10 and not directory_entry)
                    or (directory_entry and entry.file_size != 0)
                    or (method == zipfile.ZIP_STORED and entry.file_size != entry.compress_size)):
                raise ValueError("Unsupported ZIP member type or size")
            if entry.file_size > expansion_limit(entry.compress_size, MAX_MEMBER):
                raise ArchiveLimit("ZIP member expansion exceeds its limit")
            members.append(ZipMember(name, directory_entry, entry.file_size, stat.S_IMODE(mode),
                                     entry.date_time, data_offset, entry.compress_size, method, entry.CRC))
        if source.tell() != start or consumed_directory != central_size:
            raise ValueError("Unexpected ZIP directory position")
    return members


@contextmanager
def zip_payload(source, member: ZipMember):
    source.seek(member.offset)
    if member.method == zipfile.ZIP_STORED:
        yield (source.read(min(CHUNK, member.size - offset)) for offset in range(0, member.size, CHUNK))
    else:
        limit = expansion_limit(member.compressed, MAX_MEMBER)
        with io.BufferedReader(DecodedReader(source, "deflate", member.compressed, limit)) as reader:
            yield iter(lambda: reader.read(CHUNK), b"")
