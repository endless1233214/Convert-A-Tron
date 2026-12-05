from __future__ import annotations

import errno
import os
import subprocess

def run(command: list[str], *, observe=None) -> None:
    # The parent owns wall-clock timeout and kills the worker's process group.
    env = {**os.environ, "LC_ALL": "C"}
    with subprocess.Popen(command, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env) as process:
        tail = b""
        space = None
        while chunk := process.stderr.read1(4096):
            if observe is not None:
                observe(chunk)
            text = (tail + chunk).lower()
            if b"no space left on device" in text:
                space = errno.ENOSPC
            if b"disk quota exceeded" in text:
                space = errno.EDQUOT
            tail = text[-64:]
        if code := process.wait():
            if space:
                raise OSError(space, "Engine exceeded temporary storage capacity")
            raise subprocess.CalledProcessError(code, command)
