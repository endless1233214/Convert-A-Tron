from __future__ import annotations

from pathlib import Path
from .. import config
from ..formats import AUDIO_OUTPUTS
from ..queue_progress import MediaProgress
from .common import run

DEMUXERS = {"m4a": "mov", "mp4": "mov", "mov": "mov", "mkv": "matroska", "webm": "matroska"}
AUDIO_CODECS = {"mp3": "libmp3lame", "wav": "pcm_s16le", "flac": "flac",
                "ogg": "libvorbis", "m4a": "aac", "aac": "aac"}
VIDEO_CODECS = {"mp4": ("libx264", "aac"), "mov": ("libx264", "aac"),
                "mkv": ("libx264", "aac"), "webm": ("libvpx-vp9", "libopus"),
                "avi": ("mpeg4", "libmp3lame")}


def ebml_doc_type(head: bytes) -> str | None:
    def vint(offset: int, *, identifier: bool = False) -> tuple[int, int]:
        if offset >= len(head) or head[offset] == 0:
            raise ValueError("Invalid EBML integer")
        first = head[offset]
        length = 9 - first.bit_length()
        if offset + length > len(head):
            raise ValueError("Truncated EBML integer")
        raw = int.from_bytes(head[offset:offset + length], "big")
        return (raw if identifier else raw ^ (1 << (7 * length))), offset + length

    size, cursor = vint(4)
    end = cursor + size
    if end > len(head):
        return None
    while cursor < end:
        tag, cursor = vint(cursor, identifier=True)
        length, cursor = vint(cursor)
        if cursor + length > end:
            return None
        if tag == 0x4282:
            return {b"webm": "webm", b"matroska": "mkv"}.get(head[cursor:cursor + length])
        cursor += length
    return None


def convert(source: Path, destination: Path, input_format: str, output_format: str, *,
            report_progress: bool = False) -> None:
    arguments = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
                 "-protocol_whitelist", "file,pipe", "-f", DEMUXERS.get(input_format, input_format),
                 "-max_alloc", str(128 * config.MIB), "-threads", "2", "-i", str(source),
                 "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn",
                 "-filter_threads", "1"]
    if output_format in AUDIO_OUTPUTS:
        arguments.extend(["-map", "0:a:0", "-vn", "-c:a", AUDIO_CODECS[output_format]])
    else:
        video, audio = VIDEO_CODECS[output_format]
        arguments.extend(["-map", "0:V:0", "-map", "0:a:0?", "-c:v", video, "-pix_fmt",
                          "yuv420p", "-threads", "2", "-c:a", audio])
    if report_progress:
        arguments.extend(["-nostats", "-stats_period", "0.5", "-progress", "pipe:2"])
        run([*arguments, str(destination)], observe=MediaProgress(destination.parent))
    else:
        run([*arguments, str(destination)])
