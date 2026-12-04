"""Synthetic qualification of a disposable disk-backed instance."""
from __future__ import annotations

import io
import json
import os
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from PIL import Image
from pypdf import PdfWriter

from scripts.measure_candidate import address, await_cleanup, counters, docker


def formats(container: str) -> list[tuple[str, bytes, str, str]]:
    raster = io.BytesIO()
    Image.effect_noise((1280, 960), 48).convert("RGB").save(raster, "BMP")
    movie = subprocess.check_output(
        ["docker", "exec", container, "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         "color=s=320x240:r=10:d=0.5", "-c:v", "libx264", "-threads", "1", "-f", "matroska", "pipe:1"],
        timeout=20,
    )
    pages = io.BytesIO()
    pdf = PdfWriter()
    pdf.add_blank_page(width=144, height=144)
    pdf.write(pages)
    office = io.BytesIO()
    with zipfile.ZipFile(office, "w") as package:
        package.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        package.writestr("META-INF/manifest.xml", '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"><manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/><manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/></manifest:manifest>')
        package.writestr("content.xml", '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body><office:text><text:p>Disposable fixture</text:p></office:text></office:body></office:document-content>')
    return [("bmp", raster.getvalue(), "png", "/api/convert"), ("mkv", movie, "webm", "/api/convert"),
            ("odt", office.getvalue(), "pdf", "/api/convert"), ("pdf", pages.getvalue(), "zip", "/api/pdf-to-images")]


def conversion(url, fixture, *, slow=False):
    source, blob, output, endpoint = fixture
    with httpx.Client(base_url=url, timeout=60) as client:
        params = {"files": {"file": (f"input.{source}", blob)},
                  "data": {"output_format": output} if endpoint == "/api/convert" else None}
        if slow:
            def drip():
                yield b'--cat\r\nContent-Disposition: form-data; name="file"; filename="input.bmp"\r\n\r\n'
                for start in range(0, len(blob), 131072):
                    yield blob[start:start + 131072]
                    time.sleep(0.035)
                yield b'\r\n--cat\r\nContent-Disposition: form-data; name="output_format"\r\n\r\npng\r\n--cat--\r\n'
            params = {"content": drip(), "headers": {"Content-Type": "multipart/form-data; boundary=cat"}}
        with client.stream("POST", endpoint, **params) as reply:
            size = 0
            for chunk in reply.iter_bytes(65536):
                size += len(chunk)
                if slow:
                    time.sleep(0.03)
            if reply.status_code == 200:
                assert size == int(reply.headers["content-length"]) and size > 0
            return reply.status_code, size


def exhaust_and_recover(container, url, fixture):
    probe = """
import errno, os, sys
from app.adapters.common import run
from pathlib import Path
path = Path('/data/quota-filler')
fs = os.statvfs('/data')
free = fs.f_bavail * fs.f_frsize
code='import os; os.posix_fallocate(os.open("/data/kernel-cap-test", os.O_CREAT|os.O_RDWR, 0o600), 0, 1024**3)'
try:
    run([sys.executable, '-c', code])
except OSError as exc:
    assert exc.errno == errno.ENOSPC
else:
    raise AssertionError("Kernel allowed allocation past test filesystem capacity")
Path('/data/kernel-cap-test').unlink(missing_ok=True)
with path.open('xb') as handle:
    os.posix_fallocate(handle.fileno(), 0, free - 3*1024**2)
"""
    try:
        docker("exec", container, "python", "-c", probe)
        code, _ = conversion(url, fixture)
        assert code == 507, code
    finally:
        docker("exec", container, "python", "-c",
               'from pathlib import Path; [Path("/data",name).unlink(missing_ok=True) for name in ("quota-filler","kernel-cap-test")]')
    assert conversion(url, fixture)[0] == 200 and await_cleanup(container)


def restart(container, url, fixture):
    with httpx.Client(base_url=url, timeout=10) as client:
        stage = client.post("/api/identify", files={"file": ("lost.bmp", fixture[1])})
        token = stage.json()["upload_token"]
        docker("kill", container)
        docker("start", container)
        url = address(container)
        assert await_cleanup(container)
        client.base_url = url
        assert client.post("/api/staged/convert", headers={"Authorization": "Bearer " + token,
                                                           "X-Conversion-Output": "png"}).status_code == 404
    assert conversion(url, fixture)[0] == 200


def retention_contention(url, fixture):
    def from_empty_browser():
        with httpx.Client(base_url=url, timeout=30) as client:
            response = client.post("/api/identify", files={"file": ("held.bmp", fixture[1])})
            assert response.status_code == 200, response.text
            return (response.json()["upload_token"], dict(response.cookies))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: from_empty_browser(), range(2)))
    assert first[1].keys().isdisjoint(second[1].keys())
    with httpx.Client(base_url=url, cookies={**first[1], **second[1]}, timeout=30) as client:
        assert client.post("/api/identify", files={"file": ("extra.bmp", fixture[1])}).status_code == 429
        assert conversion(url, fixture)[0] == 200

        def consume():
            return client.post("/api/staged/convert", data={"upload_token": first[0], "output": "png"}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: consume(), range(2)))
        assert sorted(statuses) == [200, 404], statuses
        assert client.delete("/api/staged", headers={"Authorization": "Bearer " + second[0]}).status_code == 204


def memory_limit(container):
    docker("exec", "-e", "WORKER_MEMORY_MB=96", container, "python", "-c", r"""
import resource
from pathlib import Path
from app.isolation import configure_worker
job = Path("/data/benign-memory-probe")
job.mkdir()
configure_worker(job)
assert resource.getrlimit(resource.RLIMIT_AS)[0] == 96 * 1024**2
try:
    bytearray(128 * 1024**2)
except MemoryError:
    pass
else:
    raise AssertionError("Address-space limit was not enforced")
""")
    docker("exec", container, "rmdir", "/data/benign-memory-probe")


def large(container, url):
    """Transfer a sparse, syntactically valid PCM WAV to disk and cancel it."""
    payload = 2 * 1024**3 + 8 * 1024**2
    with tempfile.TemporaryFile() as audio, httpx.Client(base_url=url, timeout=120) as client:
        audio.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", payload + 36, b"WAVE", b"fmt ", 16, 1, 1,
                                16000, 32000, 2, 16, b"data", payload))
        audio.truncate(payload + 44)
        audio.seek(0)
        start = time.monotonic()
        reply = client.post("/api/identify", files={"file": ("sparse-pcm", audio, "audio/wav")})
        elapsed = time.monotonic() - start
        data = reply.json()
        assert reply.status_code == 200 and data["format"] == "wav" and data["upload_token"], data
        usage = counters(container)
        assert client.delete("/api/staged", headers={"Authorization": "Bearer " + data["upload_token"]}).status_code == 204
        assert await_cleanup(container)
        return {"mode": "large", "input_bytes": payload + 44, "seconds": round(elapsed, 2),
                "mib_per_second": round((payload + 44) / 2**20 / elapsed, 1), "usage_after_stage": usage,
                "remaining_jobs": 0, "conversion_performed": False}


def endurance(container, url, fixtures, seconds):
    start = time.monotonic()
    disk = []
    health = []
    flag = threading.Event()
    counts = Counter()
    total = 0
    before = counters(container)

    def monitor():
        sample_at = 0.0
        with httpx.Client(base_url=url) as client:
            while not flag.is_set():
                now = time.monotonic()
                assert client.get("/health", timeout=2).json()["status"] == "ok"
                health.append(time.monotonic() - now)
                if now >= sample_at:
                    disk.append(counters(container))
                    sample_at = now + 3
                flag.wait(0.5)

    with ThreadPoolExecutor(max_workers=3) as tasks:
        check = tasks.submit(monitor)
        index = 0
        try:
            while time.monotonic() - start < seconds:
                batch = [fixtures[index % len(fixtures)], fixtures[(index + 1) % len(fixtures)]]
                for part, future in [(part, tasks.submit(conversion, url, part)) for part in batch]:
                    status, size = future.result()
                    assert status == 200, (part[0], status)
                    counts[part[0]] += 1
                    total += size
                index += 2
                time.sleep(0.4)
                if index % 100 == 0:
                    print(f"Endurance: {index} conversions in {time.monotonic() - start:.1f}s",
                          file=sys.stderr, flush=True)
        finally:
            active_error = sys.exception()
            flag.set()
            try:
                check.result()
            except Exception as monitor_error:
                if active_error is None:
                    raise
                active_error.add_note(f"Concurrent monitor error: {monitor_error}")
    after = counters(container)
    assert len(counts) == len(fixtures) and await_cleanup(container)
    assert after["pids_limit_hits"] == before["pids_limit_hits"], "Container reached its PID limit"
    elapsed = time.monotonic() - start
    return {"mode": "endurance", "duration_seconds": round(elapsed, 2), "operations": counts,
            "output_bytes": total, "operations_per_minute": round(sum(counts.values()) * 60 / elapsed, 2),
            "cpu_seconds": round((after["cpu_usec"] - before["cpu_usec"]) / 1_000_000, 2),
            "memory_peak_bytes": after["memory_peak_bytes"], "health_samples": len(health),
            "peak_sampled_pids": max(row["pids_current"] for row in disk),
            "health_median_ms": round(statistics.median(health) * 1000, 1), "health_max_ms": round(max(health) * 1000, 1),
            "peak_sampled_disk_bytes": max(row["scratch_used_bytes:/data"] for row in disk), "remaining_jobs": 0}


def main(container, mode, duration):
    url = address(container)
    assert httpx.get(url + "/api/capabilities").json()["scratch_mode"] == "disk"
    if mode == "large":
        return large(container, url)
    fixtures = formats(container)
    if mode == "endurance":
        return endurance(container, url, fixtures, int(duration))
    for fixture in fixtures:
        code, _ = conversion(url, fixture)
        assert code == 200, (fixture[0], code)
    assert conversion(url, fixtures[0], slow=True)[0] == 200
    retention_contention(url, fixtures[0])
    memory_limit(container)
    exhaust_and_recover(container, url, fixtures[0])
    restart(container, url, fixtures[0])
    return {"mode": "disk-smoke", "formats": [part[0] for part in fixtures], "slow_transfer": True,
            "kernel_exhaustion_and_http_507": True, "abrupt_restart_and_recovery": True,
            "concurrent_claim_and_staged_contention": True, "worker_address_space_exhaustion": True,
            "remaining_jobs": 0}


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:]), sort_keys=True))
