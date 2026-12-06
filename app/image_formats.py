"""Advanced image formats and header checks shared by both execution paths."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ImageFormat:
    label: str
    extensions: tuple[str, ...]
    mime: str
    pillow: str
    codec: str | None = None


ADVANCED_IMAGES = {
    "avif": ImageFormat("AVIF", ("avif",), "image/avif", "AVIF", "avif"),
    "ico": ImageFormat("ICO", ("ico",), "image/vnd.microsoft.icon", "ICO"),
    "tga": ImageFormat("TGA", ("tga", "targa"), "image/x-tga", "TGA"),
    "jp2": ImageFormat("JPEG 2000", ("jp2", "j2k", "j2c", "jpc"), "image/jp2", "JPEG2000", "jpg_2000"),
    "pcx": ImageFormat("PCX", ("pcx",), "image/x-pcx", "PCX"),
    "pbm": ImageFormat("PBM", ("pbm",), "image/x-portable-bitmap", "PPM"),
    "pgm": ImageFormat("PGM", ("pgm",), "image/x-portable-graymap", "PPM"),
    "ppm": ImageFormat("PPM", ("ppm",), "image/x-portable-pixmap", "PPM"),
    "qoi": ImageFormat("QOI", ("qoi",), "image/qoi", "QOI"),
}

NETPBM = {b"P1": "pbm", b"P4": "pbm", b"P2": "pgm", b"P5": "pgm", b"P3": "ppm", b"P6": "ppm"}


def iso_brands(head: bytes) -> set[bytes]:
    length = int.from_bytes(head[:4], "big")
    return {head[8:12], *(head[i:i + 4] for i in range(16, min(length, len(head)) - 3, 4))}


def heic_output_signature(head: bytes) -> bool:
    # The writer emits a single HEVC-coded still with an HEIC major brand.
    return head[4:8] == b"ftyp" and head[8:12] == b"heic"


def tga_header(head: bytes) -> bool:
    # TGA has no leading magic. Accept only true-color, 24/32-bit image types
    # with no palette, after checking formats with distinctive headers.
    return (
        len(head) >= 18 and head[1] == 0 and head[2] in (2, 10) and head[3:8] == bytes(5)
        and int.from_bytes(head[12:14], "little") > 0 and int.from_bytes(head[14:16], "little") > 0
        and head[16] in (24, 32) and not head[17] & 0xC0 and (head[17] & 15) in (0, head[16] - 24)
    )


def advanced_signature(head: bytes) -> str | None:
    if head[4:8] == b"ftyp" and iso_brands(head) & {b"avif", b"avis"}:
        return "avif"
    if head.startswith(b"\x00\x00\x01\x00") and len(head) >= 6:
        return "ico"
    if head.startswith((b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\xff\x4f\xff\x51")):
        return "jp2"
    if (len(head) >= 128 and head[0] == 10 and head[1] in (0, 2, 3, 5)
            and head[2] == 1 and head[3] in (1, 2, 4, 8)):
        return "pcx"
    if len(head) >= 3 and head[2] in b"\t\n\v\f\r ":
        if netpbm := NETPBM.get(head[:2]):
            return netpbm
    if head.startswith(b"qoif"):
        return "qoi"
    return None


MAX_HEIC_PIXELS = 16_000_000
MAX_HEIC_SIDE = 8192


def heic_geometry_allowed(width: int | None, height: int | None) -> bool:
    return (all(side is None or 0 < side <= MAX_HEIC_SIDE for side in (width, height))
            and (width is None or height is None or width * height <= MAX_HEIC_PIXELS))
