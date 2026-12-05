"""Storage contract for the opt-in queue. The application never provisions mounts."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import sys
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .landlock import file_identity
from .recovery_fence import _identifier, _record
from .storage import fs_bytes, mount_types

MIB = 1024 * 1024
PAGE_SIZE = 4096
DB_PAGES = 4096
MIN_CONTROL_BYTES = 64 * MIB
MIN_CONTROL_INODES = 128
ROLES = ("control", "data", "workspace")


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_file(path: Path, mode: int = 0o600) -> int:
    return os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, mode)


def sync_json(path: Path, value: dict) -> None:
    with os.fdopen(private_file(path), "w", encoding="ascii") as stream:
        json.dump(value, stream, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)


@contextmanager
def locked_root(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_gid != os.getgid() or info.st_mode & 0o077:
            raise RuntimeError("Queue mount must be private and service-owned")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


@dataclass(frozen=True)
class QueueMounts:
    control: Path
    data: Path
    workspace: Path
    mode: str
    control_limit: int
    data_limit: int
    workspace_limit: int
    workspace_inodes: int

    @classmethod
    def configured(cls, mode: str) -> QueueMounts:
        return cls(*(Path(os.environ[f"QUEUE_{name.upper()}_DIR"]) for name in ROLES), mode,
                   *(int(os.environ[key]) * MIB for key in
                     ("QUEUE_CONTROL_LIMIT_MB", "QUEUE_DATA_LIMIT_MB", "QUEUE_WORKSPACE_LIMIT_MB")),
                   int(os.environ["QUEUE_WORKSPACE_INODES"]))

    def verify_mounts(self) -> None:
        if sys.platform != "linux" or self.mode not in {"disk", "tmpfs"}:
            raise RuntimeError("Queue requires qualified Linux storage")
        expected = "ext4" if self.mode == "disk" else "tmpfs"
        info = Path("/proc/self/mountinfo").read_text()
        devices = set()
        for role in ROLES:
            path = getattr(self, role)
            if path != path.resolve(strict=True) or path == Path("/"):
                raise RuntimeError("Queue paths must be real private mount roots")
            types, nested = mount_types(path, info)
            if nested or types != [expected]:
                raise RuntimeError(f"Queue {role} requires one dedicated {expected} mount")
            if not any(fields[3] == "/" and fields[4] == str(path) for fields in
                       (line.split() for line in info.splitlines())):
                raise RuntimeError("Queue storage cannot be a bind of a filesystem subdirectory")
            device = path.stat().st_dev
            if device in devices:
                raise RuntimeError("Queue mounts must be independent filesystems")
            devices.add(device)
            capacity, _ = fs_bytes(path)
            inodes = os.statvfs(path).f_files
            if not 0 < capacity <= getattr(self, f"{role}_limit") or inodes <= 0:
                raise RuntimeError(f"Queue {role} exceeds its configured-capacity contract")
            if role == "control" and (capacity < MIN_CONTROL_BYTES or inodes < MIN_CONTROL_INODES):
                raise RuntimeError("Control filesystem cannot accommodate database and rollback journal")
            if role == "workspace" and inodes > self.workspace_inodes:
                raise RuntimeError("Workspace inode cap exceeds its configured ceiling")

    @contextmanager
    def open(self, *, initialize: bool = False):
        self.verify_mounts()
        with ExitStack() as stack:
            roots = {role: stack.enter_context(locked_root(getattr(self, role))) for role in ROLES}
            common = {"mode": self.mode, "workspace_limit": self.workspace_limit,
                      "workspace_inodes": self.workspace_inodes, "data_limit": self.data_limit,
                      "control_limit": self.control_limit}
            if initialize:
                if any(os.listdir(fd) for fd in roots.values()):
                    raise RuntimeError("Store initialization requires three empty filesystems")
                identity = uuid.uuid4().hex
                # A failed bootstrap leaves visible markers and refuses automatic recreation.
                for role in ROLES:
                    sync_json(getattr(self, role) / ".queue-store", {**common, "store": identity, "role": role})
                for name in ("incoming", "objects", "results", "quarantine"):
                    (self.data / name).mkdir(mode=0o700)
                sync_directory(self.data)
            else:
                records = {role: _record(fd, ".queue-store") for role, fd in roots.items()}
                identity = records["control"].get("store")
                if not _identifier(identity) or any(records[role] != {**common, "store": identity, "role": role}
                                                    for role in ROLES):
                    raise RuntimeError("Queue filesystem identities do not match")
                for name in ("incoming", "objects", "results", "quarantine"):
                    directory = (self.data / name).lstat()
                    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                            or directory.st_mode & 0o077 or directory.st_dev != self.data.stat().st_dev):
                        raise RuntimeError("Unsafe queue object directory")
            yield identity


def assert_regular(fd: int, size: int | None = None) -> os.stat_result:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or size is not None and size != info.st_size):
        raise RuntimeError("Queue object identity does not match")
    return info


def verify_input(path: Path, size: int, digest: str) -> tuple[int, int, int, int, int]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        before = assert_regular(stream.fileno(), size)
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
        after = assert_regular(stream.fileno(), size)
        identity = file_identity(before)
        if (actual != digest or identity != file_identity(after)
                or identity != file_identity(path.stat(follow_symlinks=False))):
            raise RuntimeError("Retained object integrity check failed")
        return identity


def remove_input(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    sync_directory(path.parent)
