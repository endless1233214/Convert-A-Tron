"""Record the signed native runtime's media capabilities in the exact image."""
import json
import os
import platform
import subprocess

from app.media_formats import AUDIO_ENCODERS, MEDIA, VIDEO_ENCODERS


def describe(*args: str) -> str:
    return subprocess.check_output(["ffmpeg", "-hide_banner", *args], text=True, stderr=subprocess.STDOUT)


inventory = {
    "revision": os.environ.get("CANDIDATE_REVISION"),
    "machine": platform.machine(),
    "version": describe("-version"),
    "available": {name: describe(f"-{name}") for name in
                  ("demuxers", "muxers", "decoders", "encoders", "pix_fmts", "sample_fmts")},
    "profiles": {kind: vars(profile) for kind, profile in MEDIA.items()},
}

encoders = {*AUDIO_ENCODERS.values(), *VIDEO_ENCODERS.values(),
            *(f"pcm_{kind}{depth}{endian}" for kind, depths in (("s", (16, 24, 32)), ("f", (32, 64)))
              for depth in depths for endian in ("le", "be"))}
decoders = {"mp3", "flac", "vorbis", "opus", "aac", "alac", "ac3", "wmav2", "mp2",
            "h264", "vp9", "av1", "libdav1d", "mpeg4", "mpeg2video", "wmv2",
            *(name for name in encoders if name.startswith("pcm_"))}
for category, names in (
    ("encoder", encoders),
    ("decoder", decoders),
    ("demuxer", {profile.demuxer for profile in MEDIA.values()}),
    ("muxer", {profile.muxer for profile in MEDIA.values()}),
):
    entries = {name: describe("-h", f"{category}={name}") for name in sorted(names)}
    for name, help_text in entries.items():
        if "Unknown" in help_text or "is not recognized" in help_text:
            raise RuntimeError(f"Missing planned {category}: {name}")
    inventory[category] = entries

print(json.dumps(inventory, indent=2))
