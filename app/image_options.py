"""Strict, capability-bound image options shared by HTTP and workers."""
from __future__ import annotations

import json
import re

MAX_IMAGE_FRAMES = 64
OPTIONS_BY_OUTPUT = {
    "jpg": ("quality", "background"),
    "avif": ("quality",),
    "webp": ("quality", "lossless"),
    "pcx": ("background",),
    "pbm": ("background",),
    "pgm": ("background",),
    "ppm": ("background",),
}
SEQUENCES = {"gif", "webp", "avif", "tiff", "png", "heic"}


def image_options(source: str, destination: str) -> tuple[str, ...]:
    allowed = (*OPTIONS_BY_OUTPUT.get(destination, ()), "strip_metadata")
    return (*allowed, "frame") if source in SEQUENCES else allowed


def parse_options(raw: str) -> dict:
    if not raw:
        return {}
    if len(raw) > 256:
        raise ValueError("Conversion options exceed their size limit")

    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("Duplicate conversion options")
        return values

    try:
        options = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError("Expected an object of conversion options") from None
    if not isinstance(options, dict):
        raise ValueError("Expected an object of conversion options")
    return options


def validate_options(allowed: tuple[str, ...], options: dict, characteristics: dict) -> dict:
    for key, value in options.items():
        if key not in allowed:
            raise ValueError("Option unavailable for this conversion")
        if key == "quality" and type(value) is int and 1 <= value <= 100:
            continue
        if key in {"strip_metadata", "lossless"} and type(value) is bool:
            continue
        if key == "background" and isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            continue
        if key == "frame" and type(value) is int and 0 <= value < characteristics.get("frames", 1):
            continue
        raise ValueError(f"Invalid {key} option")
    if options.get("lossless") and "quality" in options:
        raise ValueError("Quality applies to lossy encoding")
    return options


def image_fidelity(source: str, destination: str) -> tuple[str, str]:
    if destination == "ico":
        note = "Fits onto a transparent square up to 256 px and embeds the standard sizes that fit, 16 px and up."
    elif destination == "png":
        note = "Keeps alpha and supported grayscale precision. Other color modes may become 8-bit RGB."
    elif destination == "jpg":
        note = "Lossy JPEG. Alpha is composited over white by default. Color modes may become 8-bit RGB."
    elif destination == "avif":
        note = "Lossy 8-bit AVIF with alpha. The quality setting controls color compression."
    elif destination == "webp":
        note = "8-bit WebP with alpha. The default is lossy."
    elif destination in {"pbm", "pgm", "ppm", "pcx"}:
        mode = {"pbm": "1-bit monochrome", "pgm": "8-bit grayscale", "ppm": "8-bit RGB", "pcx": "8-bit RGB"}[destination]
        note = f"Writes {mode}. Alpha is composited over white by default."
    elif destination == "gif":
        note = "Quantizes to at most 256 colors with single-level transparency."
    elif destination in {"qoi", "tga", "jp2"}:
        note = "Keeps alpha with 8-bit color. Color data is encoded losslessly."
    else:
        note = "Transparency, bit depth and color representation may change."
    metadata = (" A compatible ICC profile can be retained. Other metadata may be omitted."
                if destination in {"jpg", "png", "webp", "tiff", "avif"} else " Metadata may be omitted.")
    behavior = "lossy" if destination in {"jpg", "webp", "gif", "avif", "pbm", "pgm"} else "transformation"
    return behavior, "Writes one frame or page. " + note + metadata
