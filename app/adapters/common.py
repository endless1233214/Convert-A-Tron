from __future__ import annotations

import subprocess

def run(command: list[str]) -> None:
    # The parent owns wall-clock timeout and kills the worker's process group.
    subprocess.run(command, check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
