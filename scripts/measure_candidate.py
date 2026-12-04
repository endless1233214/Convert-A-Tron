"""Measure a benign, bounded workload on unchanged qualified container images."""
from __future__ import annotations

import io
import json
import socket
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import httpx
from PIL import Image

SIZE = (3072, 3072)
SEQUENTIAL_SECONDS = 10
CONCURRENT_SECONDS = 15


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=15).strip()


def address(container: str) -> str:
    url = "http://" + docker("port", container, "8080/tcp")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if httpx.get(url + "/health", timeout=1).json()["status"] == "ok":
                return url
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("Candidate did not become healthy")


def counters(container: str) -> dict:
    cpu, peak, pids, blocked, _, *mounts = docker("exec", container, "sh", "-c",
                                  "awk '/^usage_usec /{print $2}' /sys/fs/cgroup/cpu.stat; "
                                  "cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/pids.current; "
                                  "awk '/^max /{print $2}' /sys/fs/cgroup/pids.events; df -k /tmp /data").splitlines()
    return {"cpu_usec": int(cpu), "memory_peak_bytes": int(peak),
            "pids_current": int(pids), "pids_limit_hits": int(blocked),
            **{f"scratch_used_bytes:{line.split()[-1]}": int(line.split()[2]) * 1024 for line in mounts}}


def test_interruption(url: str) -> None:
    location = urlsplit(url)
    with socket.create_connection((location.hostname, location.port), timeout=3) as sock:
        sock.sendall(b"POST /api/identify HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                     b"Content-Type: multipart/form-data; boundary=bench\r\nContent-Length: 2000\r\n\r\n"
                     b"--bench\r\nContent-Disposition: form-data; name=\"file\"; filename=\"test.bmp\"\r\n\r\nBM")


def no_jobs(container: str) -> bool:
    return docker("exec", container, "sh", "-c", 'find /data/jobs -mindepth 1 -maxdepth 1 -print') == ""


def await_cleanup(container: str, timeout: float = 3) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if no_jobs(container):
            return True
        time.sleep(0.15)
    return False


def run(normal: str, small: str) -> dict:
    url, constrained = address(normal), address(small)
    fixture = io.BytesIO()
    # A textured raster exercises the encoders and disk as well as upload bandwidth.
    Image.effect_noise(SIZE, 48).convert("RGB").save(fixture, "BMP")
    blob = fixture.getvalue()
    assert 24 * 2**20 < len(blob) <= 32 * 2**20
    test_interruption(url)
    samples: list[dict] = []
    health: list[float] = []
    errors: list[str] = []
    finished = threading.Event()

    def usage() -> None:
        try:
            while not finished.is_set():
                samples.append(counters(normal))
                finished.wait(0.15)
        except Exception as exc:
            errors.append(str(exc))

    def responsiveness() -> None:
        try:
            with httpx.Client(base_url=url) as client:
                while not finished.is_set():
                    when = time.monotonic()
                    response = client.get("/health", timeout=2)
                    assert response.json()["status"] == "ok"
                    health.append(time.monotonic() - when)
                    finished.wait(0.15)
        except Exception as exc:
            errors.append(str(exc))

    def upload(selected_url: str = url) -> int:
        with httpx.Client(base_url=selected_url, timeout=30) as client:
            reply = client.post("/api/convert", files={"file": ("large-fixture", blob)},
                                data={"output_format": "png"})
            if reply.status_code == 200:
                with Image.open(io.BytesIO(reply.content)) as result:
                    assert (result.format, result.size) == ("PNG", SIZE)
            return reply.status_code

    before = counters(normal)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:
        watchers = [pool.submit(usage), pool.submit(responsiveness)]
        try:
            sequential: Counter[int] = Counter()
            while time.monotonic() - start < SEQUENTIAL_SECONDS or sum(sequential.values()) < 4:
                sequential[upload()] += 1
            concurrent: Counter[int] = Counter()
            concurrent_start = time.monotonic()
            while time.monotonic() - concurrent_start < CONCURRENT_SECONDS:
                concurrent.update(pool.map(lambda _: upload(), range(6)))
        finally:
            finished.set()
            for future in watchers:
                future.result(timeout=5)
    elapsed = time.monotonic() - start
    after = counters(normal)
    assert not errors, errors
    assert set(sequential) == {200}, sequential
    assert concurrent[200] >= 2 and concurrent[429] >= 1 and set(concurrent) <= {200, 429}, concurrent
    assert health and max(health) < 2 and await_cleanup(normal)

    limited = upload(constrained)
    assert limited == 507 and await_cleanup(small), limited
    assert httpx.get(constrained + "/health", timeout=2).json()["status"] == "ok"

    with httpx.Client(base_url=url, timeout=5) as client:
        image = io.BytesIO()
        Image.new("RGB", (16, 16)).save(image, "PNG")
        staged = client.post("/api/identify", files={"file": ("expiry-test", image.getvalue())}).json()
        token = staged["upload_token"]
        assert await_cleanup(normal, timeout=6)
        assert client.post("/api/staged/convert", headers={"Authorization": "Bearer " + token,
                                                           "X-Conversion-Output": "jpg"}).status_code == 404
    cpu_seconds = (after["cpu_usec"] - before["cpu_usec"]) / 1_000_000
    return {
        "fixture_bytes": len(blob), "sequential_status_counts": sequential, "concurrent_status_counts": concurrent,
        "sequential_seconds": round(concurrent_start - start, 3), "concurrent_seconds": round(elapsed - (concurrent_start - start), 3),
        "exhaustion_status": limited, "workload_seconds": round(elapsed, 3),
        "cpu_seconds": round(cpu_seconds, 3), "mean_single_core_cpu_percent": round(100 * cpu_seconds / elapsed, 1),
        "cgroup_memory_peak_bytes": after["memory_peak_bytes"], "health_samples": len(health),
        "health_median_ms": round(statistics.median(health) * 1000, 1), "health_max_ms": round(max(health) * 1000, 1),
        "scratch_sample_count": len(samples),
        "sampled_data_peak_bytes": max(sample["scratch_used_bytes:/data"] for sample in samples),
        "sampled_spool_peak_bytes": max(sample["scratch_used_bytes:/tmp"] for sample in samples),
        "interrupted_upload_and_expired_session_cleaned": True,
    }


if __name__ == "__main__":
    print(json.dumps(run(*sys.argv[1:]), sort_keys=True))
