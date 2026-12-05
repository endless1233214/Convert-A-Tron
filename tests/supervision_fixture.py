"""Benign synthetic workloads for the opt-in container supervision harness."""
from __future__ import annotations

import ctypes
import errno
import json
import os
import signal
import socket
import sys
import time
import uuid
from pathlib import Path

from app.landlock import file_identity
from app.recovery_fence import Lifetime
from app.supervision import Attempt, Outcome, require_container_foreground

DATA = Path("/data")
CONTROL = Path("/control")
ITEM = DATA / "canonical"
WORK = DATA / "attempt"
PNG = b"\x89PNG\r\n\x1a\nsynthetic-result"


def abi_version() -> int:
    seccomp = ctypes.CDLL("libseccomp.so.2")
    libc = ctypes.CDLL(None, use_errno=True)
    syscall = seccomp.seccomp_syscall_resolve_name(b"landlock_create_ruleset")
    abi = libc.syscall(syscall, 0, 0, 1)
    assert abi >= 3
    return abi


def _expect_denied(operation) -> None:
    try:
        operation()
    except PermissionError:
        return
    raise AssertionError("Operation unexpectedly succeeded")


def normal(workspace: Path, source: Path) -> int:
    assert source.read_bytes() == b"canonical"
    _expect_denied(lambda: source.write_bytes(b"mutation"))
    _expect_denied(lambda: source.chmod(0o666))
    for target in (DATA / "sibling" / "private", DATA / "final" / "private", CONTROL / "lifetime.json",
                   CONTROL / "credentials", CONTROL / "recover.json"):
        _expect_denied(target.read_bytes)
        _expect_denied(lambda: target.write_bytes(b"mutation"))
    _expect_denied(lambda: os.kill(os.getppid(), 0))
    _expect_denied(lambda: socket.socket(socket.AF_UNIX))
    (workspace / "output.png").write_bytes(PNG)
    return 0


def result(workspace: Path, source: Path) -> int:
    (workspace / "output.png").write_bytes(PNG)
    return 0


def failure(workspace: Path, source: Path) -> int:
    return 1


def descendants(workspace: Path, source: Path) -> int:
    orphan = workspace.name == "orphan"
    if os.fork() != 0:
        if orphan:
            until = time.monotonic() + 1
            marker = workspace / "writes"
            while time.monotonic() < until:
                if marker.exists() and marker.stat().st_size > 1:
                    break
                time.sleep(0.01)
            return 0
        while True:
            time.sleep(0.1)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (workspace / "pid").write_text(str(os.getpid()))
    with (workspace / "writes").open("ab", buffering=0) as stream:
        while True:
            stream.write(b"x")
            time.sleep(0.02)


def exhaust(workspace: Path, source: Path) -> int:
    path = workspace / "blocks"
    try:
        with path.open("wb", buffering=0) as stream:
            for _ in range(32):
                stream.write(b"x" * 4096)
    except OSError as exc:
        assert exc.errno == errno.ENOSPC
    else:
        raise AssertionError("Workspace byte cap was not enforced")
    path.unlink()
    try:
        for count in range(128):
            (workspace / f"inode-{count}").touch()
    except OSError as exc:
        assert exc.errno == errno.ENOSPC
    else:
        raise AssertionError("Workspace inode cap was not enforced")
    return 0


def launch(lifetime: Lifetime, path: Path, worker: str, timeout: float = 2):
    return Attempt.create(path, ITEM).start(lifetime, f"app.supervision_fixture:{worker}", timeout)


def writing(path: Path) -> None:
    deadline = time.monotonic() + 3
    marker = path / "writes"
    while time.monotonic() < deadline:
        if marker.exists() and marker.stat().st_size > 1:
            return
        time.sleep(0.01)
    raise AssertionError("Descendant did not start writing")


def reaped(path: Path) -> None:
    writing(path)
    marker = path / "writes"
    before = marker.stat().st_size
    assert not Path(f'/proc/{(path / "pid").read_text()}').exists()
    time.sleep(0.15)
    assert marker.stat().st_size == before


def denied_publication(finished) -> None:
    try:
        with finished.verified_result("png"):
            pass
    except RuntimeError:
        return
    raise AssertionError("Unfenced or unsuccessful output was offered")


def suite(lifetime: Lifetime) -> None:
    ITEM.write_bytes(b"canonical")
    for name in ("sibling", "final"):
        folder = DATA / name
        folder.mkdir(mode=0o700)
        (folder / "private").write_bytes(b"private")
    for name in ("credentials", "recover.json"):
        (CONTROL / name).write_bytes(b"private")

    attempt = launch(lifetime, WORK, "normal").wait()
    assert attempt.outcome is Outcome.SUCCESS
    with attempt.verified_result("png") as (fd, size, digest):
        assert os.read(fd, size) == PNG
    path = WORK / "output.png"
    path.write_bytes(PNG[:-1] + b"X")
    try:
        with attempt.verified_result("png", expected_size=size, expected_digest=digest):
            raise AssertionError("Same-size corruption accepted")
    except ValueError:
        pass
    path.unlink()
    path.symlink_to(DATA / "sibling" / "private")
    try:
        with attempt.verified_result("png"):
            raise AssertionError("Symlink result accepted")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 503
    path.unlink()
    try:
        with attempt.verified_result("png"):
            raise AssertionError("Missing result accepted")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 503

    prior = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        try:
            launch(lifetime, DATA / "discarded-status", "failure")
            raise AssertionError("Launch accepted with ignored SIGCHLD")
        except RuntimeError:
            pass
    finally:
        signal.signal(signal.SIGCHLD, prior)

    pinned = file_identity(ITEM.stat())
    replacement = ITEM.with_suffix('.replacement')
    replacement.write_bytes(b'canonical')
    replacement.replace(ITEM)
    swapped = Attempt.create(DATA / 'swapped-input', ITEM).start(
        lifetime, 'app.supervision_fixture:result', 2, input_identity=pinned).wait()
    assert swapped.outcome is Outcome.FAILURE
    denied_publication(swapped)
    failed = launch(lifetime, DATA / "failed", "failure").wait()
    assert failed.outcome is Outcome.FAILURE
    denied_publication(failed)
    orphan = launch(lifetime, DATA / "orphan", "descendants").wait()
    assert orphan.outcome is Outcome.SUCCESS
    reaped(DATA / "orphan")

    for name, expected in (("timeout", Outcome.TIMEOUT), ("cancel", Outcome.CANCELLED)):
        path = DATA / name
        running = launch(lifetime, path, "descendants", timeout=1.5)
        writing(path)
        if name == "cancel":
            running.cancel()
        finished = running.wait()
        assert finished.outcome is expected
        denied_publication(finished)
        reaped(path)

    bounded = Attempt(Path("/bounded"), ITEM).start(lifetime, "app.supervision_fixture:exhaust", 2, workspace_limit=(65536, 32))
    assert bounded.wait().outcome is Outcome.SUCCESS
    (CONTROL / "after-exhaustion").write_text("independent control blocks and inodes")
    (CONTROL / "recover.json").unlink()
    print("PASS normal failure orphan timeout cancellation blocks inodes and retained isolation", flush=True)


def host_action(mode: str) -> None:
    if mode == "size":
        print((WORK / "writes").stat().st_size)
    elif mode in ("approve", "stale", "wrong-store"):
        lifetime = json.loads((CONTROL / "lifetime.json").read_bytes())
        record = {"store": lifetime["store"], "dirty": lifetime["dirty"], "nonce": uuid.uuid4().hex}
        if mode == "stale":
            record["dirty"] = uuid.uuid4().hex
        if mode == "wrong-store":
            record["store"] = uuid.uuid4().hex
        (CONTROL / "last-approval").write_text(json.dumps(record))
        approval = CONTROL / "recover.json"
        approval.touch(mode=0o600)
        approval.write_text(json.dumps(record))
    elif mode == "replay":
        approval = CONTROL / "recover.json"
        approval.touch(mode=0o600)
        approval.write_bytes((CONTROL / "last-approval").read_bytes())


def main(mode: str) -> None:
    require_container_foreground()
    if mode in ("size", "approve", "stale", "wrong-store", "replay"):
        host_action(mode)
        return
    if mode == "in-place":
        import subprocess
        command = "from app.supervision import require_container_foreground; require_container_foreground()"
        child = subprocess.run([sys.executable, "-c", command], capture_output=True)
        assert child.returncode != 0 and b"foreground" in child.stderr
        print("PASS refused nested service", flush=True)
        return
    try:
        with Lifetime.open(CONTROL, recovery=mode.startswith("recover"), shutdown=lambda: None) as lifetime:
            if mode in ("reject", "recover-reject"):
                raise AssertionError("Recovery or competing controller was accepted")
            if mode == "suite":
                print(f"Landlock ABI {abi_version()} on {os.uname().machine}", flush=True)
                suite(lifetime)
                from app.retained_adapters import exercise
                exercise(DATA, lifetime)
            elif mode == 'matrix':
                from app.retained_matrix import exercise_matrix
                exercise_matrix(DATA, lifetime)
            elif mode in ("launcher", "api", "hold", "exec"):
                ITEM.write_bytes(b"canonical")
                prior = launch(lifetime, DATA / "previous", "result").wait() if mode == "launcher" else None
                running = launch(lifetime, WORK, "descendants", timeout=30)
                writing(WORK)
                if mode == "launcher":
                    os.kill(running.launcher.pid, signal.SIGKILL)
                    finished = running.wait()
                    assert finished.outcome is Outcome.UNCERTAIN
                    denied_publication(finished)
                    assert lifetime.shutdown_requested and prior.outcome is Outcome.SUCCESS
                    denied_publication(prior)
                    try:
                        with prior.publication(prior.generation):
                            raise AssertionError("Global supervision loss allowed final commit")
                    except RuntimeError:
                        pass
                    try:
                        lifetime.finish()
                        raise AssertionError("Uncertain lifetime marked clean")
                    except RuntimeError:
                        pass
                    try:
                        launch(lifetime, DATA / "after-loss", "failure")
                        raise AssertionError("New launch after supervision loss")
                    except RuntimeError:
                        pass
                    print("PASS launcher loss uncertainty prevents publication", flush=True)
                    # A dirty epoch must remain. This foreground process exits with Tini.
                    return
                if mode == "exec":
                    # Preserve the API PID and keep the old launcher paused during exec.
                    os.kill(running.launcher.pid, signal.SIGSTOP)
                    os.execv(sys.executable, [sys.executable, "-m", "app.supervision_fixture", "reject"])
                if mode == "api":
                    print("PASS killing the foreground service with an active attempt", flush=True)
                    os.kill(os.getpid(), signal.SIGKILL)
                time.sleep(0.15)
                print("ACTIVE proof: soft lease elapsed while descendant still writes", flush=True)
                time.sleep(20)
                raise AssertionError("Host should have terminated the disposable container")
            elif mode == "recover-dirty":
                print("PASS accepted matching one-use approval", flush=True)
                return
            lifetime.finish()
    except (BlockingIOError, RuntimeError, FileNotFoundError):
        if mode in ("reject", "recover-reject"):
            print("PASS blocked competing or unauthorized dirty start", flush=True)
            return
        raise


if __name__ == "__main__":
    main(sys.argv[1])
