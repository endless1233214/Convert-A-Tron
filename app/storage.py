"""Admission accounting is separate from the administrator's hard filesystem cap."""
from __future__ import annotations

import errno
import fcntl
import os
import re
import stat
import sys
from pathlib import Path

from . import config

SPACE_ERRORS = {errno.ENOSPC, errno.EDQUOT}
DISK_FILESYSTEMS = {"ext4", "xfs", "btrfs", "zfs"}


def fs_bytes(path: Path) -> tuple[int, int]:
    data = os.statvfs(path)
    return data.f_blocks * data.f_frsize, data.f_bavail * data.f_frsize


def mount_types(root: Path, mountinfo: str) -> tuple[list[str], bool]:
    def decode(value: str) -> str:
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), value)

    filesystems = []
    nested = False
    for line in mountinfo.splitlines():
        mount, _, fs = line.partition(" - ")
        point = Path(decode(mount.split()[4]))
        if point == root:
            filesystems.append(fs.split()[0])
        elif point.is_relative_to(root):
            nested = True
    return filesystems, nested


class Storage:
    def __init__(self):
        self.active = config.SCRATCH_MODE == "disk"
        self.reserved = 0
        self.lock: int | None = None

    def start(self) -> None:
        if config.SCRATCH_MODE not in {"legacy", "tmpfs", "disk"}:
            raise RuntimeError("Unknown SCRATCH_MODE")
        # Legacy preserves Docker defaults; explicit tmpfs and disk require mount validation.
        if config.SCRATCH_MODE == "legacy":
            return
        root = config.DATA_DIR
        original = Path(os.getenv("DATA_DIR", str(root)))
        if sys.platform != "linux" or original != root or root == Path("/"):
            raise RuntimeError("Scratch requires a real, absolute Linux mount path")
        info = root.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_gid != os.getgid() or info.st_mode & 0o077:
            raise RuntimeError("Scratch mount must be owned by the service UID/GID and private (0700)")
        filesystems, nested = mount_types(root, Path("/proc/self/mountinfo").read_text())
        if nested or len(filesystems) != 1:
            raise RuntimeError("Scratch requires one exact dedicated mount with no nested mounts")
        permitted = DISK_FILESYSTEMS if self.active else {"tmpfs"}
        if filesystems[0] not in permitted:
            raise RuntimeError("Scratch mount does not match SCRATCH_MODE")
        jobs = root / "jobs"
        jobs.mkdir(mode=0o700, exist_ok=True)
        job_info = jobs.lstat()
        if not stat.S_ISDIR(job_info.st_mode) or job_info.st_uid != os.getuid() or job_info.st_dev != info.st_dev:
            raise RuntimeError("Scratch jobs must be within the approved mount")
        if self.active:
            capacity, _ = fs_bytes(root)
            if not config.DISK_BUDGET_MB * config.MIB <= capacity <= config.DISK_MOUNT_LIMIT_MB * config.MIB:
                raise RuntimeError("Disk scratch capacity does not match the configured kernel and application bounds")
        fd = os.open(root / ".convert-a-tron.lock", os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        try:
            lock = os.fstat(fd)
            if not stat.S_ISREG(lock.st_mode) or lock.st_uid != os.getuid() or lock.st_nlink != 1 or lock.st_mode & 0o077:
                raise RuntimeError("Unsafe scratch instance lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(fd)
            raise
        self.lock = fd

    def close(self) -> None:
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None

    def resize(self, old: int, new: int) -> None:
        if not self.active:
            return
        delta = new - old
        if delta > 0:
            total = self.reserved + delta
            # This is conservative planning; kernel enforcement remains on the dedicated mount.
            if total > config.DISK_BUDGET_MB * config.MIB or delta > fs_bytes(config.DATA_DIR)[1]:
                raise OSError(errno.ENOSPC, "Scratch storage reservation unavailable")
        self.reserved += delta


def planned_bytes(uploads: int, *, conversion: bool = True) -> int:
    extra = (2 * config.MAX_OUTPUT_MB + config.WORKSPACE_MARGIN_MB) if conversion else 1
    return uploads + extra * config.MIB
