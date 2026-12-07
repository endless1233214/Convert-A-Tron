"""Run opt-in supervision tests using a local, already-built candidate image."""
from __future__ import annotations

import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "supervision_fixture.py"
SOURCE = ROOT / "app"
BASE = ["--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--pids-limit=64", "--memory=512m",
        "--env=PYTHONDONTWRITEBYTECODE=1", "--env=REQUIRE_WORKER_ISOLATION=1"]


def docker(*args, check=True, timeout=40) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise RuntimeError(f"Docker command failed ({result.returncode}): {result.stdout}{result.stderr}")
    return result.stdout.strip()


@contextmanager
def fixture_volumes(image: str):
    token = f"cat-supervision-{uuid.uuid4().hex[:12]}"
    mounts = []
    volumes = []
    try:
        for target in ("data", "control"):
            volume = docker("volume", "create", f"{token}-{target}")
            volumes.append(volume)
            mounts.extend(("--mount", f"type=volume,src={volume},dst=/{target}"))
        docker("run", "--rm", *BASE, "--user=0:0", "--cap-add=CHOWN", "--cap-add=FOWNER", *mounts, "--entrypoint=/bin/sh",
               image, "-ec", "chmod 700 /data /control; chown 568:568 /data /control")
        yield token, mounts
    finally:
        for volume in volumes:
            docker("volume", "rm", volume)


def run_suite(image: str, *, mount_source: bool = False) -> None:
    base = [*BASE, "--tmpfs=/tmp:size=64m,mode=1777", "--tmpfs=/bounded:size=64k,nr_inodes=32,mode=0700,uid=568,gid=568",
            "--mount", f"type=bind,src={FIXTURE},dst=/app/app/supervision_fixture.py,readonly",
            "--mount", f"type=bind,src={ROOT / 'tests' / 'retained_adapters.py'},dst=/app/app/retained_adapters.py,readonly",
            "--mount", f"type=bind,src={ROOT / 'tests' / 'retained_matrix.py'},dst=/app/app/retained_matrix.py,readonly",
            "--mount", f"type=bind,src={ROOT / 'tests' / 'image_fixtures.py'},dst=/app/app/image_fixtures.py,readonly",
            "--mount", f"type=bind,src={ROOT / 'tests' / 'office_fixtures.py'},dst=/app/app/office_fixtures.py,readonly",
            "--mount", f"type=bind,src={ROOT / 'tests' / 'media_fixtures.py'},dst=/app/app/media_fixtures.py,readonly",
            "--mount", f"type=bind,src={ROOT / 'tests' / 'archive_fixtures.py'},dst=/app/app/archive_fixtures.py,readonly"]
    if mount_source:
        # Local development can reuse dependencies from the verified 004A image.
        # Candidate CI intentionally tests the source already inside the built image.
        for name in ("isolation.py", "landlock.py", "recovery_fence.py", "supervision.py", "retained_worker.py", "converters.py", "adapters/office.py", "adapters/image.py"):
            base.extend(("--mount", f"type=bind,src={SOURCE / name},dst=/app/app/{name},readonly"))

    def cmd(mounts, mode, *flags):
        return [*flags, *base, *mounts, image, "python", "-m", "app.supervision_fixture", mode]

    def run(mounts, mode):
        name = f"cat-supervision-{mode}-{uuid.uuid4().hex[:12]}"
        try:
            if mode == "matrix":
                subprocess.run(["docker", "run", *cmd(mounts, mode, "--rm", "--name", name)],
                               check=True, timeout=900)
                return ""
            output = docker("run", *cmd(mounts, mode, "--rm", "--name", name))
        except subprocess.TimeoutExpired:
            docker("rm", "-f", name, check=False)
            raise
        if output and mode != "size":
            print(output, flush=True)
        return output

    def frozen(mounts):
        marker_size = int(run(mounts, "size"))
        time.sleep(0.2)
        assert marker_size > 1 and int(run(mounts, "size")) == marker_size

    with fixture_volumes(image) as (_, mounts):
        run(mounts, "suite")
        run(mounts, "in-place")

    with fixture_volumes(image) as (_, mounts):
        run(mounts, 'matrix')

    with fixture_volumes(image) as (_, mounts):
        run(mounts, "launcher")
        frozen(mounts)
        run(mounts, "reject")

    with fixture_volumes(image) as (_, mounts):
        assert "blocked competing or unauthorized dirty start" in run(mounts, "exec")
        frozen(mounts)
        print("PASS refused in-place exec with an active old worker tree", flush=True)

    with fixture_volumes(image) as (token, mounts):
        name = token + "-api"
        docker("run", *cmd(mounts, "api", "--detach", "--name", name))
        try:
            assert docker("wait", name) == "137"
            print(docker("logs", name), flush=True)
            assert docker("inspect", "--format={{.State.Running}}", name) == "false"
            frozen(mounts)
            run(mounts, "reject")
        finally:
            docker("rm", "-f", name)

    with fixture_volumes(image) as (token, mounts):
        name = token + "-active"
        docker("run", *cmd(mounts, "hold", "--detach", "--name", name))
        try:
            deadline = time.monotonic() + 8
            while "ACTIVE proof" not in docker("logs", name):
                if time.monotonic() >= deadline:
                    raise RuntimeError("Active descendant marker missing")
                time.sleep(0.05)
            print(docker("logs", name), flush=True)
            run(mounts, "reject")
            shared = subprocess.run(["docker", "run", *cmd(mounts, "in-place", "--rm", f"--pid=container:{name}")],
                                    capture_output=True, text=True, timeout=10)
            assert shared.returncode != 0 and "foreground" in shared.stderr
            print("PASS refused shared PID namespace", flush=True)
            before = int(run(mounts, "size"))
            time.sleep(0.12)
            assert int(run(mounts, "size")) > before
            docker("kill", name)
            assert docker("wait", name) == "137"
            frozen(mounts)
            run(mounts, "reject")
            for invalid in ("wrong-store", "stale"):
                run(mounts, invalid)
                run(mounts, "recover-reject")
            run(mounts, "approve")
            run(mounts, "recover-dirty")
            run(mounts, "replay")
            run(mounts, "recover-reject")
            run(mounts, "approve")
            run(mounts, "recover-clean")
            print("PASS whole-container fence, contention, expired lease and one-use approval", flush=True)
        finally:
            docker("rm", "-f", name)


if __name__ == "__main__":
    assert len(sys.argv) in (2, 3) and (len(sys.argv) == 2 or sys.argv[2] == "--mount-current-source")
    run_suite(sys.argv[1], mount_source=len(sys.argv) == 3)
