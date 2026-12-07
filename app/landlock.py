"""A narrow, unprivileged Linux filesystem policy for a single conversion job."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path

EXECUTE, WRITE_FILE, READ_FILE, READ_DIR = (1 << n for n in range(4))
REMOVE_DIR, REMOVE_FILE, MAKE_CHAR, MAKE_DIR, MAKE_REG, MAKE_SOCK, MAKE_FIFO, MAKE_BLOCK, MAKE_SYM = (
    1 << n for n in range(4, 13)
)
REFER, TRUNCATE, IOCTL_DEV = (1 << n for n in range(13, 16))
READ_TREE = READ_FILE | READ_DIR
JOB_ACCESS = (READ_TREE | WRITE_FILE | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_REG |
              MAKE_SOCK | MAKE_FIFO | TRUNCATE | REFER)
RUNTIME_EXEC = ("/usr/bin", "/usr/lib", "/usr/lib64", "/usr/libexec", "/lib", "/lib64", "/opt/venv",
                "/opt/ffmpeg/bin", "/opt/ffmpeg/lib", "/opt/parser-libs/lib")
RUNTIME_READ = (
    "/usr/share/fonts", "/usr/share/fontconfig", "/usr/share/libreoffice", "/usr/share/mime",
    "/usr/share/hunspell", "/usr/share/icu", "/usr/share/i18n", "/usr/share/zoneinfo",
    "/usr/share/color", "/usr/share/poppler", "/usr/share/glib-2.0", "/usr/share/locale",
    "/var/cache/fontconfig", "/etc/fonts", "/etc/libreoffice", "/etc/ld.so.cache",
    "/etc/localtime", "/etc/passwd", "/etc/group", "/etc/nsswitch.conf", "/proc/meminfo", "/proc/cpuinfo",
)
APP_CODE = Path(__file__).resolve().parent


class Ruleset(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64), ("handled_access_net", ctypes.c_uint64),
                ("scoped", ctypes.c_uint64)]


class PathRule(ctypes.Structure):
    _layout_ = "ms"  # The kernel UAPI declares this struct packed.
    _pack_ = 1
    _fields_ = [("access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def prctl(option: int, argument: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    code = libc.prctl(option, argument, 0, 0, 0)
    if code < 0:
        raise OSError(ctypes.get_errno(), "Could not configure process security")


def file_identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def restrict_filesystem(job: Path, *, retained_input: Path | None = None, retained_identity=None) -> int:
    """Require ABI 3 (truncate) and add optional device/IPC protections."""
    libseccomp = ctypes.CDLL("libseccomp.so.2")
    libseccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long

    def sys(name: bytes, *args) -> int:
        ident = libseccomp.seccomp_syscall_resolve_name(name)
        if ident < 0:
            raise RuntimeError("Required Landlock syscall is unknown")
        result = libc.syscall(ctypes.c_long(ident), *args)
        if result < 0:
            raise OSError(ctypes.get_errno(), "Required Landlock operation failed")
        return result

    create, add, restrict = b"landlock_create_ruleset", b"landlock_add_rule", b"landlock_restrict_self"
    abi = sys(create, ctypes.c_void_p(), ctypes.c_size_t(0), ctypes.c_uint(1))
    if abi < 3:
        raise RuntimeError("Landlock ABI 3 or newer is required")
    rights = (1 << (16 if abi >= 5 else 15)) - 1
    # ABI 6 controls connections to outside abstract Unix sockets and signals.
    attr = Ruleset(rights, 0, 3 if abi >= 6 else 0)
    attr_size = 24 if abi >= 6 else 16 if abi >= 4 else 8
    fd = sys(create, ctypes.byref(attr), ctypes.c_size_t(attr_size), ctypes.c_uint(0))

    def allow(path: Path, access: int, *, optional: bool = False, canonical: bool = False) -> None:
        import stat

        flags = os.O_PATH | os.O_CLOEXEC
        if canonical:
            flags |= os.O_NOFOLLOW
        try:
            parent = os.open(path, flags)
        except FileNotFoundError:
            if optional:
                return
            raise
        try:
            info = os.fstat(parent)
            if canonical and (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                              or retained_identity is not None and file_identity(info) != retained_identity):
                raise RuntimeError("Invalid retained input identity")
            if not stat.S_ISDIR(info.st_mode):
                access &= EXECUTE | READ_FILE | WRITE_FILE | TRUNCATE | IOCTL_DEV
            rule = PathRule(access, parent)
            sys(add, ctypes.c_int(fd), ctypes.c_int(1), ctypes.byref(rule), ctypes.c_uint(0))
        finally:
            os.close(parent)

    try:
        allow(APP_CODE, READ_TREE)
        for path in RUNTIME_EXEC:
            allow(Path(path), READ_TREE | EXECUTE, optional=True)
        for path in RUNTIME_READ:
            allow(Path(path), READ_TREE, optional=True)
        allow(Path("/dev/null"), READ_FILE | WRITE_FILE)
        allow(Path("/dev/urandom"), READ_FILE)
        allow(job, JOB_ACCESS)
        if retained_input is not None:
            allow(retained_input, READ_FILE, canonical=True)
        prctl(38, 1)  # PR_SET_NO_NEW_PRIVS
        sys(restrict, ctypes.c_int(fd), ctypes.c_uint(0))
    finally:
        os.close(fd)
    return abi
