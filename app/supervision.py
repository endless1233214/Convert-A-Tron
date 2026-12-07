"""One Linux subreaper per synchronous conversion, adapted from the queue launcher."""
from __future__ import annotations

import math
import os
import select
import signal
import sys
import time
from contextlib import suppress
from enum import IntEnum
from pathlib import Path

from .isolation import protect_worker_lifetime
from .landlock import prctl

START_SECONDS = 2.0
GRACE_SECONDS = 0.2
REAP_SECONDS = 2.0
POLL_SECONDS = 0.025


class Outcome(IntEnum):
    SUCCESS = 0
    FAILURE = 65
    CANCELLED = 66
    STORAGE = 73
    UNCERTAIN = 70
    TIMEOUT = 124


def require_container_foreground() -> None:
    if (sys.platform != "linux" or os.getppid() != 1
            or not os.path.samefile("/proc/1/exe", "/usr/bin/tini")
            or Path("/proc/1/task/1/children").read_text().split() != [str(os.getpid())]):
        raise RuntimeError("Conversion supervision requires the single foreground process under container Tini")
    prctl(4, 0)


def signal_group(leader: int, sig: int) -> None:
    with suppress(ProcessLookupError):
        os.killpg(leader, sig)


def reap() -> bool:
    deadline = time.monotonic() + REAP_SECONDS
    while time.monotonic() < deadline:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return True
        if not pid:
            time.sleep(POLL_SECONDS)
    return False


def worker(parent: int, ready: int, lock: int, operation: str, path: Path, extension: str, output: str) -> None:
    try:
        os.close(lock)
        null = os.open("/dev/null", os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        os.close(null)
        os.setsid()
        protect_worker_lifetime(parent)
        os.write(ready, b"R")
        os.close(ready)
        from .worker import run_job

        os._exit(run_job(operation, path, extension, output))
    except BaseException:
        os._exit(Outcome.FAILURE)


def launch(parent: int, lock: int, timeout: float, operation: str, path: Path, extension: str, output: str) -> Outcome:
    if os.getppid() != parent or not math.isfinite(timeout) or timeout <= 0:
        return Outcome.UNCERTAIN
    prctl(4, 0)
    prctl(36, 1)  # PR_SET_CHILD_SUBREAPER
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    control = select.poll()
    control.register(0, select.POLLIN | select.POLLHUP | select.POLLERR)
    reader, writer = os.pipe2(os.O_CLOEXEC)
    supervisor = os.getpid()
    leader = os.fork()
    if not leader:
        os.close(reader)
        worker(supervisor, writer, lock, operation, path, extension, output)
        os._exit(Outcome.FAILURE)
    os.close(writer)
    try:
        if not select.select([reader], [], [], START_SECONDS)[0] or os.read(reader, 1) != b"R":
            with suppress(ProcessLookupError):
                os.kill(leader, signal.SIGKILL)
            reap()
            return Outcome.UNCERTAIN
    finally:
        os.close(reader)

    try:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            event = control.poll(max(0, math.ceil(min(left, POLL_SECONDS) * 1000)))
            if event or time.monotonic() >= deadline:
                outcome = Outcome.TIMEOUT
                if event:
                    outcome = Outcome.CANCELLED if os.read(0, 1) == b"C" else Outcome.FAILURE
                signal_group(leader, signal.SIGTERM)
                time.sleep(GRACE_SECONDS)
                break
            status = os.waitid(os.P_PID, leader, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if status is None:
                continue
            outcome = Outcome.FAILURE
            if status.si_code == os.CLD_EXITED and status.si_status in tuple(Outcome):
                outcome = Outcome(status.si_status)
            elif status.si_code == os.CLD_KILLED and status.si_status in (signal.SIGXCPU, signal.SIGXFSZ):
                outcome = Outcome.TIMEOUT if status.si_status == signal.SIGXCPU else Outcome.STORAGE
            break
    finally:
        # WNOWAIT pins the group leader until the last signal. Reap adopted children as well.
        signal_group(leader, signal.SIGKILL)
    return outcome if reap() else Outcome.UNCERTAIN


if __name__ == "__main__":
    try:
        parent, lock, timeout, operation, directory, extension, output = sys.argv[1:]
        result = launch(int(parent), int(lock), float(timeout), operation, Path(directory), extension, output)
    except (OSError, RuntimeError, ValueError):
        result = Outcome.UNCERTAIN
    os.write(1, bytes([result]))
    sys.exit(result)
