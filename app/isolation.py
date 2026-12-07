from __future__ import annotations

import ctypes
import errno
import os
import resource
import socket
import sys

from . import config
from .landlock import prctl, restrict_filesystem

ALLOW = 0x7FFF0000
DENY = 0x00050000 | errno.EPERM
COMPARE_NE = 1


class ArgumentComparison(ctypes.Structure):
    _fields_ = [
        ("argument", ctypes.c_uint),
        ("operator", ctypes.c_int),
        ("value", ctypes.c_uint64),
        ("mask", ctypes.c_uint64),
    ]


def disable_worker_network(*, retained_input: bool = False) -> None:
    """Install an inherited Linux filter before any conversion parser runs."""
    seccomp = ctypes.CDLL("libseccomp.so.2")
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint,
        ctypes.POINTER(ArgumentComparison),
    ]
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_release.restype = None

    context = seccomp.seccomp_init(ALLOW)
    if not context:
        raise RuntimeError("Could not initialize worker isolation")

    def deny(name: bytes, *, unix_only: bool = False) -> None:
        syscall = seccomp.seccomp_syscall_resolve_name(name)
        if syscall < 0:
            raise RuntimeError("Worker isolation syscall unavailable")
        # Local IPC is used by LibreOffice. All other socket families are denied.
        comparison = ArgumentComparison(0, COMPARE_NE, socket.AF_UNIX, 0) if unix_only else None
        if seccomp.seccomp_rule_add_array(context, DENY, syscall, int(unix_only), comparison):
            raise RuntimeError("Could not add a worker isolation rule")

    try:
        deny(b"socket", unix_only=not retained_input)
        deny(b"socketpair", unix_only=not retained_input)
        for name in (b"io_uring_setup", b"io_uring_enter", b"io_uring_register",
                     b"setsid", b"setpgid", b"unshare", b"setns", b"ptrace",
                     b"pidfd_getfd", b"process_vm_readv", b"process_vm_writev"):
            deny(name)
        if retained_input:
            # ABI 3–5 do not scope signals. Retained attempts cannot signal their supervisor.
            for name in (b"kill", b"tkill", b"tgkill", b"pidfd_send_signal", b"rt_sigqueueinfo",
                         b"rt_tgsigqueueinfo"):
                deny(name)
            # Landlock protects input bytes. Deny inode metadata changes for retained attempts.
            for name in (b"fchmod", b"fchmodat", b"fchmodat2", b"fchown", b"fchownat", b"utimensat",
                         b"setxattr", b"lsetxattr", b"fsetxattr", b"removexattr", b"lremovexattr",
                         b"fremovexattr", b"setxattrat", b"removexattrat", b"ioctl"):
                deny(name)
            machine = os.uname().machine
            if machine == "x86_64":
                for name in (b"chmod", b"chown", b"lchown", b"utime", b"utimes", b"futimesat"):
                    deny(name)
            elif machine != "aarch64":
                raise RuntimeError("Retained-input seccomp policy is not qualified on this architecture")
        if seccomp.seccomp_load(context):
            raise RuntimeError("Could not activate worker isolation")
    finally:
        seccomp.seccomp_release(context)


def configure_worker(job=None, *, retained_input=None, retained_identity=None) -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (config.CONVERSION_TIMEOUT_SECONDS, config.CONVERSION_TIMEOUT_SECONDS))
    output = config.MAX_OUTPUT_MB * config.MIB
    resource.setrlimit(resource.RLIMIT_FSIZE, (output, output))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform == "linux":
        prctl(4, 0)  # PR_SET_DUMPABLE: block same-UID inspection by sibling processes.
        memory = config.WORKER_MEMORY_MB * config.MIB
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        disable_worker_network(retained_input=config.REQUIRE_WORKER_ISOLATION or retained_input is not None)
        if config.REQUIRE_WORKER_ISOLATION or retained_input is not None:
            if job is None:
                raise RuntimeError("A private job directory is required")
            restrict_filesystem(job, retained_input=retained_input, retained_identity=retained_identity)
    elif config.REQUIRE_WORKER_ISOLATION or retained_input is not None:
        raise RuntimeError("Worker isolation requires Linux")


def protect_worker_lifetime(parent: int) -> None:
    if sys.platform == "linux":
        import signal
        prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
        if os.getppid() != parent:
            raise RuntimeError("Conversion service was lost during worker startup")
