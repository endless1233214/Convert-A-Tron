"""Opt-in Linux execution supervision. No production request path starts this launcher."""
from __future__ import annotations

import hashlib
import importlib
import math
import os
import select
import signal
import stat
import subprocess
import sys
import time
import threading
import uuid
from contextlib import contextmanager, suppress
from functools import wraps
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING

from . import config
from .execution import WORKER_ENV
from .isolation import configure_worker, protect_worker_lifetime
from .landlock import file_identity, prctl
from .worker_result import SIGNATURE_BYTES, checked_fd, matches_output

if TYPE_CHECKING:
    from .recovery_fence import Lifetime

POLL_SECONDS = 0.025
START_SECONDS = 2.0
GRACE_SECONDS = 0.2
REAP_SECONDS = 2.0
_active_launchers: set[int] = set()
_supervision_lost = False
_state_lock = threading.RLock()


def serialized(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        with _state_lock:
            return function(*args, **kwargs)
    return guarded


class Outcome(IntEnum):
    SUCCESS = 0
    FAILURE = 65
    CANCELLED = 66
    TIMEOUT = 67
    STORAGE = 73
    UNCERTAIN = 70


@serialized
def require_quiescence() -> None:
    if _supervision_lost or _active_launchers:
        raise RuntimeError("Execution lifetime cannot be marked clean")


def require_container_foreground() -> None:
    # The deployment must also prohibit shared PID namespaces and docker exec as an entrypoint.
    if sys.platform != "linux" or os.getppid() != 1 or not os.path.samefile("/proc/1/exe", "/usr/bin/tini"):
        raise RuntimeError("Supervision requires the sole foreground process under container Tini")
    children = Path("/proc/1/task/1/children").read_text().split()
    if children != [str(os.getpid())]:
        raise RuntimeError("Supervision requires an exclusive container lifetime")
    prctl(4, 0)


@dataclass
class Attempt:
    path: Path
    retained_input: Path
    generation: str = field(default_factory=lambda: uuid.uuid4().hex)
    _started: bool = field(default=False, init=False)

    @classmethod
    def create(cls, path: Path, retained_input: Path, *, generation: str | None = None) -> Attempt:
        parent = path.parent.resolve(strict=True)
        source = retained_input.parent.resolve(strict=True) / retained_input.name
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Invalid retained input")
        workspace = parent / path.name
        if source.is_relative_to(workspace) or workspace == parent:
            raise ValueError("Workspace must be separate from retained input")
        if generation is not None and (workspace.name != generation or len(generation) != 32
                                       or any(c not in '0123456789abcdef' for c in generation)):
            raise ValueError("Invalid attempt generation")
        workspace.mkdir(mode=0o700)  # An existing attempt is never reused.
        return cls(workspace, source) if generation is None else cls(workspace, source, generation)

    @serialized
    def start(self, lifetime: Lifetime, entry: str, timeout: float,
              *, workspace_limit: tuple[int, int] | None = None, arguments: tuple[str, ...] = (),
              output_limit_mb: int | None = None, input_identity=None) -> RunningAttempt:
        """Start trusted application code under an open, dirty execution lifetime."""
        require_container_foreground()
        lifetime.require_active()
        if signal.getsignal(signal.SIGCHLD) is signal.SIG_IGN:
            raise RuntimeError("Foreground process cannot discard launcher exit status")
        if _supervision_lost:
            raise RuntimeError("Execution supervisor failed; whole-container teardown is required")
        if self._started or self.retained_input.is_relative_to(self.path):
            raise RuntimeError("Attempt directories may only serve one execution and no retained input")
        if workspace_limit is not None and min(workspace_limit) <= 0:
            raise ValueError("Invalid workspace capacity or inode limit")
        if not math.isfinite(timeout) or not 0 < timeout <= config.CONVERSION_TIMEOUT_SECONDS:
            raise ValueError("Invalid attempt deadline")
        env = {key: os.environ[key] for key in WORKER_ENV if key in os.environ}
        if output_limit_mb is not None:
            if not 0 < output_limit_mb <= config.MAX_OUTPUT_MB:
                raise ValueError('Invalid output limit')
            env['MAX_OUTPUT_MB'] = str(output_limit_mb)
        env.update(HOME=str(self.path), TMPDIR=str(self.path), XDG_CONFIG_HOME=str(self.path / ".config"),
                   XDG_CACHE_HOME=str(self.path / ".cache"), XDG_RUNTIME_DIR=str(self.path),
                   SAL_USE_VCLPLUGIN="svp")
        limits = workspace_limit or (0, 0)
        process = subprocess.Popen(
            [sys.executable, "-m", "app.supervision", str(os.getpid()), str(self.path), str(self.retained_input),
             entry, str(timeout), str(limits[0]), str(limits[1]),
             ','.join(map(str,input_identity)) if input_identity is not None else '', *arguments],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
        )
        self._started = True
        os.set_blocking(process.stdin.fileno(), False)
        _active_launchers.add(process.pid)
        deadline = time.monotonic() + timeout + START_SECONDS + GRACE_SECONDS + REAP_SECONDS + 1
        return RunningAttempt(self, lifetime, lifetime.epoch, self.generation, process, deadline)


@dataclass
class RunningAttempt:
    attempt: Attempt
    lifetime: Lifetime
    epoch: str
    generation: str
    launcher: subprocess.Popen
    deadline: float
    cancel_requested: bool = False
    _finished: FinishedAttempt | None = field(default=None, init=False)
    _wait_lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    @serialized
    def cancel(self) -> None:
        if self.cancel_requested or self._finished is not None:
            return
        self.cancel_requested = True
        with suppress(OSError, ValueError):
            os.write(self.launcher.stdin.fileno(), b"C")

    def wait(self) -> FinishedAttempt:
        with self._wait_lock:
            return self._finished if self._finished is not None else self._wait()

    def _wait(self) -> FinishedAttempt:
        try:
            outcome = Outcome(self.launcher.wait(timeout=max(0, self.deadline - time.monotonic())))
            # Require the launcher's own terminal acknowledgement. The worker closes
            # this pipe before entering its sandbox and cannot forge a result.
            fd = self.launcher.stdout.fileno()
            os.set_blocking(fd, False)
            if os.read(fd, 2) != bytes([outcome]):
                outcome = Outcome.UNCERTAIN
        except (OSError, ValueError, subprocess.TimeoutExpired):
            outcome = Outcome.UNCERTAIN
        return self._accept(outcome)

    @serialized
    def _accept(self, outcome: Outcome) -> FinishedAttempt:
        global _supervision_lost
        self.launcher.stdin.close()
        self.launcher.stdout.close()
        _active_launchers.discard(self.launcher.pid)
        # UNCERTAIN is fatal to the calling foreground service. No cleanup or reuse is safe.
        if outcome is Outcome.UNCERTAIN:
            _supervision_lost = True
        if self.cancel_requested and outcome is Outcome.SUCCESS:
            outcome = Outcome.CANCELLED
        self._finished = FinishedAttempt(self.attempt, outcome, self.lifetime, self.epoch, self.generation)
        if outcome is Outcome.UNCERTAIN:
            self.lifetime.request_shutdown()
        return self._finished


@dataclass(frozen=True)
class FinishedAttempt:
    attempt: Attempt
    outcome: Outcome
    lifetime: Lifetime
    epoch: str
    generation: str

    @contextmanager
    def publication(self, generation: str):
        # Use at the final short visibility transaction, after hashing and copying.
        with _state_lock:
            self.lifetime.require_active()
            if (_supervision_lost or self.outcome is not Outcome.SUCCESS or self.epoch != self.lifetime.epoch
                    or self.generation != generation):
                raise RuntimeError("Execution lifetime does not authorize result publication")
            yield

    @contextmanager
    def verified_result(self, kind: str, *, expected_size: int | None = None, expected_digest: str | None = None):
        """Yield the same pinned descriptor that was validated and hashed."""
        with self.publication(self.generation):
            pass
        directory = os.open(self.attempt.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            # checked_fd only needs a directory descriptor.
            from .jobs import Job
            name = f"output.{kind}"
            fd, size = checked_fd(Job(self.attempt.path, directory), name, config.MAX_OUTPUT_MB * config.MIB)
            try:
                if not matches_output(os.pread(fd, SIGNATURE_BYTES, 0), kind):
                    raise ValueError("Unexpected output format")
                before = os.fstat(fd)
                with os.fdopen(os.dup(fd), "rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                os.lseek(fd, 0, os.SEEK_SET)
                after = os.fstat(fd)
                entry = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if file_identity(before) != file_identity(after) or file_identity(after) != file_identity(entry):
                    raise ValueError("Output identity changed")
                if (expected_size is not None and size != expected_size
                        or expected_digest is not None and digest != expected_digest):
                    raise ValueError("Output fingerprint changed")
                with self.publication(self.generation):
                    pass
                yield fd, size, digest
            finally:
                os.close(fd)
        finally:
            os.close(directory)


def _check_workspace(path: Path, limit: int, inode_limit: int) -> None:
    """Require an exact finite mount for a harness that opts into a hard byte ceiling."""
    from .storage import fs_bytes, mount_types

    info = path.lstat()
    if path != path.resolve(strict=True) or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("Unsafe attempt directory")
    if limit:
        types, nested = mount_types(path, Path("/proc/self/mountinfo").read_text())
        capacity, _ = fs_bytes(path)
        inodes = os.statvfs(path).f_files
        if len(types) != 1 or nested or not 0 < capacity <= limit or not 0 < inodes <= inode_limit:
            raise RuntimeError("Workspace has no verified mount limit")


def _work(parent: int, ready: int, attempt: Attempt, entry: str, args: tuple[str, ...], input_identity) -> None:
    try:
        os.setsid()
        protect_worker_lifetime(parent)
        os.write(ready, b"R")
        os.close(ready)
        null = os.open("/dev/null", os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        os.close(null)
        os.chdir(attempt.path)
        configure_worker(attempt.path, retained_input=attempt.retained_input, retained_identity=input_identity)
        module, function = entry.rsplit(":", 1)
        operation = getattr(importlib.import_module(module), function)
        result = operation(attempt.path, attempt.retained_input, *args)
        os._exit(result if result in (0, 73) else 65)
    except BaseException:
        os._exit(65)


def _control(poll: select.poll, timeout: float) -> Outcome | None:
    if not poll.poll(max(0, math.ceil(timeout * 1000))):
        return None
    # EOF is parent loss. Explicit callers use C for cancellation.
    return Outcome.CANCELLED if os.read(0, 1) == b"C" else Outcome.FAILURE


def _signal_group(leader: int, sig: int) -> None:
    # ESRCH is valid when only the unreaped zombie leader remains.
    with suppress(ProcessLookupError):
        os.killpg(leader, sig)


def _reap() -> Outcome | None:
    until = time.monotonic() + REAP_SECONDS
    while time.monotonic() < until:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return None
        if pid == 0:
            time.sleep(POLL_SECONDS)
    return Outcome.UNCERTAIN


def _launch(parent: int, attempt: Attempt, entry: str, timeout: float, limit: int, inode_limit: int,
            args: tuple[str, ...], input_identity) -> Outcome:
    if os.getppid() != parent:
        return Outcome.UNCERTAIN
    prctl(4, 0)
    prctl(36, 1)  # PR_SET_CHILD_SUBREAPER, before creating the worker.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # Keep the leader waitable until the final group signal.
    _check_workspace(attempt.path, limit, inode_limit)
    control = select.poll()
    control.register(0, select.POLLIN | select.POLLHUP | select.POLLERR)
    reader, writer = os.pipe2(os.O_CLOEXEC)
    supervisor = os.getpid()
    leader = os.fork()
    if leader == 0:
        os.close(reader)
        _work(supervisor, writer, attempt, entry, args, input_identity)
        os._exit(65)
    os.close(writer)
    try:
        if not select.select([reader], [], [], START_SECONDS)[0] or os.read(reader, 1) != b"R":
            with suppress(ProcessLookupError):
                os.kill(leader, signal.SIGKILL)
            _reap()
            return Outcome.UNCERTAIN
    finally:
        os.close(reader)

    try:
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            outcome = _control(control, min(left, POLL_SECONDS))
            if outcome is not None or time.monotonic() >= deadline:
                outcome = outcome if outcome is not None else Outcome.TIMEOUT
                _signal_group(leader, signal.SIGTERM)
                time.sleep(GRACE_SECONDS)
                break
            exited = os.waitid(os.P_PID, leader, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if exited is not None:
                outcome = Outcome.FAILURE
                if exited.si_code == os.CLD_EXITED and exited.si_status in (0, 73):
                    outcome = Outcome(exited.si_status)
                elif exited.si_code == os.CLD_KILLED and exited.si_status in (signal.SIGXCPU, signal.SIGXFSZ):
                    outcome = Outcome.TIMEOUT if exited.si_status == signal.SIGXCPU else Outcome.STORAGE
                break
    finally:
        # WNOWAIT pins the numeric group ID until the last group signal. Reaping
        # starts only after that signal and includes descendants adopted by us.
        _signal_group(leader, signal.SIGKILL)
    return _reap() or outcome


if __name__ == "__main__":
    try:
        parent, workspace, source, entry, timeout, limit, inode_limit, identity, *args = sys.argv[1:]
        expected = tuple(map(int,identity.split(','))) if identity else None
        outcome = _launch(int(parent), Attempt(Path(workspace), Path(source)), entry,
                          float(timeout), int(limit), int(inode_limit), tuple(args), expected)
    except (OSError, RuntimeError, ValueError):
        outcome = Outcome.UNCERTAIN
    os.write(1, bytes([outcome]))
    sys.exit(outcome)
