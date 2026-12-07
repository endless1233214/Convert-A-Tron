"""Canonical archive and compression formats, independent of worker parsers."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ArchiveFormat:
    label: str
    suffix: str
    mime: str
    codec: str | None = None
    stream: bool = False


ARCHIVES = {
    "zip": ArchiveFormat("ZIP", "zip", "application/zip"),
    "tar": ArchiveFormat("TAR", "tar", "application/x-tar"),
    "tgz": ArchiveFormat("TAR.GZ", "tar.gz", "application/gzip", "gz"),
    "tbz2": ArchiveFormat("TAR.BZ2", "tar.bz2", "application/x-bzip2", "bz2"),
    "txz": ArchiveFormat("TAR.XZ", "tar.xz", "application/x-xz", "xz"),
    "gz": ArchiveFormat("GZIP", "gz", "application/gzip", "gz", stream=True),
    "bz2": ArchiveFormat("BZIP2", "bz2", "application/x-bzip2", "bz2", stream=True),
    "xz": ArchiveFormat("XZ", "xz", "application/x-xz", "xz", stream=True),
}
TAR_BY_CODEC = {spec.codec: key for key, spec in ARCHIVES.items() if key != "zip" and not spec.stream}
COMPRESSION_MAGIC = {"gz": b"\x1f\x8b", "bz2": b"BZh", "xz": b"\xfd7zXZ\x00"}
TAR_MAGIC = {b"ustar\0" + b"00", b"ustar  \0"}
ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06")


def tar_signature(head: bytes) -> bool:
    return head[257:265] in TAR_MAGIC or head.startswith(bytes(1024))


def compression_signature(head: bytes) -> str | None:
    return next((codec for codec, magic in COMPRESSION_MAGIC.items() if head.startswith(magic)), None)


def split_compound_suffix(filename: str) -> tuple[str, str]:
    lower = filename.lower()
    for spec in ARCHIVES.values():
        suffix = "." + spec.suffix
        if "." in spec.suffix and len(filename) > len(suffix) and lower.endswith(suffix):
            return filename[:-len(suffix)], spec.suffix
    return filename, ""


def output_suffix(format_id: str) -> str:
    return ARCHIVES[format_id].suffix if format_id in ARCHIVES else format_id


def archive_settings(destination: str) -> dict:
    if destination == "zip":
        return {
            "compression_method": {"label": "Compression method", "choices": ("deflate", "store")},
            "compression_level": {"label": "Compression level", "min": 1, "max": 9},
        }
    codec = ARCHIVES[destination].codec
    if codec:
        return {"compression_level": {"label": "Compression level", "min": 1, "max": 6 if codec == "xz" else 9}}
    return {}


def validate_archive_options(destination: str, options: dict) -> dict:
    fields = archive_settings(destination)
    if set(options) - fields.keys():
        raise ValueError("Unknown archive option")
    for key, value in options.items():
        field = fields[key]
        if "choices" in field:
            if type(value) is not str or value not in field["choices"]:
                raise ValueError("Invalid archive compression method")
        elif type(value) is not int or not field["min"] <= value <= field["max"]:
            raise ValueError("Invalid archive compression level")
    if options.get("compression_method") == "store" and "compression_level" in options:
        raise ValueError("Stored ZIP members do not use a compression level")
    return options
