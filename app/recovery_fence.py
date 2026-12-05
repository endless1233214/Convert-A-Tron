"""Disposable execution lifetime record, separate from any queue or runtime authority."""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import signal
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path

HEX_ID = re.compile(r"[0-9a-f]{32}")


def _identifier(value: object) -> bool:
    return isinstance(value, str) and HEX_ID.fullmatch(value) is not None


def _record(root: int, name: str) -> dict:
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=root)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
            raise RuntimeError("Unsafe lifetime record")
        data = stream.read(1025)
        if len(data) > 1024:
            raise RuntimeError("Invalid lifetime record")
        value = json.loads(data)
    if not isinstance(value, dict):
        raise RuntimeError("Invalid lifetime record")
    return value


def _save(root: int, state: dict) -> None:
    name = f".lifetime-{uuid.uuid4().hex}"
    fd = os.open(name, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_CLOEXEC, 0o600, dir_fd=root)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(state, separators=(",", ":")).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, "lifetime.json", src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name, dir_fd=root)


class Lifetime:
    """A mount lock plus dirty-epoch gate. Only the offline operator attests teardown."""

    def __init__(self, root: int, state: dict, shutdown=None):
        self._root = root
        self._state = state
        self._active = True
        self._shutdown = shutdown or (lambda: os.kill(os.getpid(), signal.SIGTERM))
        self.shutdown_requested = False

    @classmethod
    @contextmanager
    def open(cls, control: Path, *, recovery: bool = False, identity: str | None = None,
             initialize: bool = False, shutdown=None):
        # 'recover.json' is created through a trusted offline operation, never from HTTP.
        root = os.open(control, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        lock = None
        try:
            info = os.fstat(root)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise RuntimeError("Unsafe control directory")
            lock = os.open(".lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600, dir_fd=root)
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
                raise RuntimeError("Unsafe control lock")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                state = _record(root, "lifetime.json")
            except FileNotFoundError:
                if identity is not None and not initialize:
                    raise RuntimeError("Missing durable execution lifetime") from None
                state = {"store": identity or uuid.uuid4().hex, "dirty": None, "used": None}
            else:
                if initialize:
                    raise RuntimeError("Execution lifetime already initialized")

            if (set(state) != {"store", "dirty", "used"} or not _identifier(state["store"])
                    or any(value is not None and not _identifier(value) for value in (state["dirty"], state["used"]))):
                raise RuntimeError("Invalid execution lifetime state")

            if identity is not None and state["store"] != identity:
                raise RuntimeError("Execution lifetime belongs to another store")

            if state["dirty"] is not None:
                if not recovery:
                    raise RuntimeError("Dirty execution lifetime requires offline approval")
                approval = _record(root, "recover.json")
                nonce = approval.get("nonce")
                if (set(approval) != {"store", "dirty", "nonce"} or approval["store"] != state["store"]
                        or approval["dirty"] != state["dirty"] or not _identifier(nonce)
                        or nonce == state["used"]):
                    raise RuntimeError("Recovery approval does not match this dirty lifetime")
                state["used"] = nonce
            elif recovery:
                raise RuntimeError("No dirty lifetime to recover")

            # Changing the epoch and recording consumption are one durable replacement.
            state["dirty"] = uuid.uuid4().hex
            _save(root, state)
            if recovery:
                os.unlink("recover.json", dir_fd=root)
                os.fsync(root)
            lifetime = cls(root, state, shutdown)
            try:
                yield lifetime
            finally:
                lifetime._active = False
        finally:
            if lock is not None:
                os.close(lock)
            os.close(root)

    @property
    def epoch(self) -> str:
        return self._state["dirty"]

    def request_shutdown(self) -> None:
        if not self.shutdown_requested:
            self.shutdown_requested = True
            self._shutdown()

    def require_active(self) -> None:
        if not self._active or self.shutdown_requested:
            raise RuntimeError("Execution lifetime is closed or clean")

    def finish(self) -> None:
        """Call only after every registered attempt and service writer is positively fenced."""
        from .supervision import _state_lock, require_quiescence

        with _state_lock:
            self.require_active()
            require_quiescence()
            self._active = False
            _save(self._root, {**self._state, "dirty": None})
