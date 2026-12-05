"""Bounded FFmpeg media-time samples for the active workspace."""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path

SAMPLE = re.compile(rb"out_time_us=([0-9]{1,13})")
FILE = "media-time"
MAX_SAMPLE_BYTES = 14


class MediaProgress:
    def __init__(self, workspace: Path):
        self.path = workspace / FILE
        self.partial = self.path.with_suffix(".next")
        # Ignore the first fragment after a truncated line.
        self.pending = b""
        self.truncated = False
        self.last = 0

    def __call__(self, chunk: bytes) -> None:
        *lines, self.pending = (self.pending + chunk).split(b"\n")
        if self.truncated and lines:
            lines.pop(0)
        self.truncated = (self.truncated and b"\n" not in chunk) or len(self.pending) > 64
        if self.truncated:
            self.pending = b""
        sample = self.last
        for line in lines:
            match = SAMPLE.fullmatch(line)
            if match:
                sample = max(sample, int(match[1]) // 1000)
        if sample <= self.last:
            return
        try:
            self.partial.write_bytes(str(sample).encode("ascii"))
            self.partial.replace(self.path)
        except OSError:
            return  # Progress is advisory. The worker independently validates its output.
        self.last = sample


def read_media_time(workspace: Path) -> int | None:
    try:
        fd = os.open(workspace / FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                return None
            if not 0 < info.st_size < MAX_SAMPLE_BYTES:
                return None
            sample = os.read(fd, MAX_SAMPLE_BYTES)
        finally:
            os.close(fd)
    except OSError:
        return None
    return int(sample) if sample.isdigit() and len(sample) == info.st_size else None
