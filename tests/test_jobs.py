from __future__ import annotations

import asyncio
import io
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import anyio
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader, PdfWriter

from app import config, execution, main, uploads
from app.jobs import Job, JobAdmission, sweep_jobs


def image_bytes(fmt="PNG", *, size=(16, 8), exif=None):
    buffer = io.BytesIO()
    kwargs = {"exif": exif} if exif is not None else {}
    Image.new("RGB", size, "green").save(buffer, fmt, **kwargs)
    return buffer.getvalue()


def pdf_bytes(*widths):
    buffer = io.BytesIO()
    writer = PdfWriter()
    for width in widths:
        writer.add_blank_page(width=width, height=72)
    writer.write(buffer)
    return buffer.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    with TestClient(main.app, raise_server_exceptions=False) as client:
        yield client
    assert list(config.JOBS_DIR.iterdir()) == []


def convert(client, name, content, format):
    return client.post("/api/convert", files={"file": (name, content)}, data={"output_format": format})


def test_tif_alias_download_name_and_content(client):
    response = convert(client, "../same.tif", image_bytes("TIFF"), "png")
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"] == 'attachment; filename="same.png"'
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.format == "PNG"
        assert image.size == (16, 8)
        image.load()


def test_remove_metadata_and_preserve_orientation(client):
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "benign metadata"
    response = client.post("/api/strip-metadata", files={"file": ("oriented.jpg", image_bytes("JPEG", exif=exif))})
    assert response.status_code == 200, response.text
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.size == (8, 16)
        assert not image.getexif()


def test_pdf_order_with_duplicate_upload_names(client):
    response = client.post("/api/merge-pdf", files=[
        ("files", ("dup.pdf", pdf_bytes(72))), ("files", ("dup.pdf", pdf_bytes(144))),
    ])
    assert response.status_code == 200, response.text
    assert [float(page.mediabox.width) for page in PdfReader(io.BytesIO(response.content)).pages] == [72, 144]


@pytest.mark.parametrize("path,field,name,fields", [
    ("/api/convert", "file", "invalid.png", {"output_format": "jpg"}),
    ("/api/strip-metadata", "file", "invalid.png", {}),
    ("/api/pdf-to-images", "file", "invalid.pdf", {}),
    ("/api/merge-pdf", "files", "invalid.pdf", {}),
])
def test_invalid_files_cleaned_and_errors_sanitized(client, path, field, name, fields):
    files = [(field, (name, b"ordinary text"))] * (2 if field == "files" else 1)
    response = client.post(path, files=files, data=fields)
    assert response.status_code == 422, response.text
    assert str(config.JOBS_DIR) not in response.text
    assert not list(config.JOBS_DIR.iterdir())


def test_validation_rejects_invalid_output_before_staging(client, monkeypatch):
    async def unexpected(*args):
        pytest.fail("validation must precede staging")
    monkeypatch.setattr(main, "stage_uploads", unexpected)
    assert convert(client, "image.png", image_bytes(), "path/to/output").status_code == 400


def test_validation_uses_actual_pair_after_identification(client):
    assert convert(client, "wrong.wav", image_bytes(), "mp4").status_code == 400
    assert convert(client, "wrong.wav", b"ordinary text", "mp4").status_code == 422


def test_upload_limits_before_job_creation(client, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    monkeypatch.setattr(config, "MAX_REQUEST_MB", 2)
    monkeypatch.setattr(config, "MAX_FILES", 2)
    assert convert(client, "large.bmp", b"x" * (config.MIB + 1), "png").status_code == 413
    assert client.post("/api/merge-pdf", files=[
        ("files", ("one.pdf", b"x" * config.MIB)),
        ("files", ("two.pdf", b"x" * config.MIB)),
    ]).status_code == 413
    assert client.post("/api/merge-pdf", files=[("files", ("x.pdf", pdf_bytes(72)))] * 3).status_code == 400


def test_upload_deadline_closes_open_file(client, monkeypatch):
    monkeypatch.setattr(config, "UPLOAD_TIMEOUT_SECONDS", 0.05)
    initial = b'--test\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\n\r\nstart'

    async def exchange():
        sent = []
        count = 0

        async def receive():
            nonlocal count
            count += 1
            if count == 1:
                return {"type": "http.request", "body": initial, "more_body": True}
            await anyio.sleep_forever()

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "POST", "path": "/api/strip-metadata", "root_path": "",
                 "headers": [(b"content-type", b"multipart/form-data; boundary=test")],
                 "query_string": b""}
        await main.app(scope, receive, send)
        return sent

    assert anyio.run(exchange)[0]["status"] == 408
    assert not list(config.JOBS_DIR.iterdir())


def test_chunked_upload_disconnect_closes_spool(client, monkeypatch):
    closed = []
    original = uploads.BoundedMultipart.close_spools

    def capture(parser):
        files = list(parser._files_to_close_on_error)
        original(parser)
        closed.extend(file.closed for file in files)

    monkeypatch.setattr(uploads.BoundedMultipart, "close_spools", capture)
    initial = (b"--test\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.png\"\r\n"
               b"Content-Type: image/png\r\n\r\n" + b"a" * (config.MIB + 10))

    async def exchange():
        messages = iter([{"type": "http.request", "body": initial, "more_body": True},
                         {"type": "http.disconnect"}])
        sent = []

        async def receive():
            return next(messages)

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "POST", "path": "/api/strip-metadata", "root_path": "",
                 "headers": [(b"content-type", b"multipart/form-data; boundary=test")],
                 "query_string": b""}
        await main.app(scope, receive, send)
        return sent

    assert anyio.run(exchange)[0]["status"] == 400
    assert closed == [True]


def test_partial_staging_removes_job_on_unexpected_error(client, monkeypatch):
    def fail(upload, path):
        path.write_bytes(b"partial")
        raise OSError("test failure")
    monkeypatch.setattr(uploads, "copy_upload", fail)
    assert convert(client, "image.png", image_bytes(), "jpg").status_code == 500
    assert not list(config.JOBS_DIR.iterdir())


def test_capacity_and_health_during_conversion(client, monkeypatch):
    worker_entered = Event()
    unblock = Event()
    original = execution.run_worker

    async def slow(job, *args):
        worker_entered.set()
        assert await anyio.to_thread.run_sync(unblock.wait, 5)
        return await original(job, *args)

    monkeypatch.setattr(execution, "run_worker", slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(convert, client, "image.png", image_bytes(), "jpg")
        try:
            assert worker_entered.wait(5)
            assert client.get("/health").status_code == 200
            assert convert(client, "image.png", image_bytes(), "jpg").status_code == 429
        finally:
            unblock.set()
        assert pending.result(timeout=10).status_code == 200


def test_expiry_respects_active_upload_and_response_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path)
    active = Job.create()
    stale = tmp_path / ("a" * 32)
    stale.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (tmp_path / ("b" * 32)).symlink_to(external, target_is_directory=True)
    old = time.time() - 3600 * 5
    os.utime(active.path, (old, old))
    os.utime(stale, (old, old))
    try:
        sweep_jobs()
        assert active.path.is_dir()
        assert not stale.exists()
        assert external.is_dir()
    finally:
        active.close()


def test_startup_and_periodic_sweeps(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(config, "JOB_SWEEP_SECONDS", 0.05)
    old = time.time() - 3600 * 5

    def abandoned(char):
        job = tmp_path / (char * 32)
        job.mkdir()
        os.utime(job, (old, old))
        return job

    first = abandoned("a")
    with TestClient(main.app):
        assert not first.exists()
        later = abandoned("b")
        for _ in range(100):
            if not later.exists():
                break
            time.sleep(0.02)
        assert not later.exists()


def test_response_stream_failure_releases_job(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path)

    async def handler(scope, receive, send):
        job = Job.create()
        scope["state"]["conversion_job"] = job
        (job.path / "output.jpg").write_bytes(b"local fixture")
        await send({"type": "http.response.start"})

    async def failed_send(message):
        assert len(list(tmp_path.iterdir())) == 1
        raise OSError("connection closed")

    async def exchange():
        app = JobAdmission(handler)
        scope = {"type": "http", "method": "POST", "path": "/api/convert"}
        with pytest.raises(OSError, match="connection closed"):
            await app(scope, None, failed_send)
        assert list(tmp_path.iterdir()) == []

    anyio.run(exchange)


def test_timeout_kills_worker_group_and_cleans_job(client, monkeypatch):
    original_spawn = asyncio.create_subprocess_exec
    probe = config.JOBS_DIR.parent / "child-ran"
    monkeypatch.setattr(config, "CONVERSION_TIMEOUT_SECONDS", 1)

    async def spawn(*args, **kwargs):
        child = f"import time; from pathlib import Path; time.sleep(2); Path({str(probe)!r}).touch()"
        parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(60)"
        return await original_spawn(sys.executable, "-c", parent, **kwargs)

    monkeypatch.setattr(execution.asyncio, "create_subprocess_exec", spawn)
    assert convert(client, "image.png", image_bytes(), "jpg").status_code == 504
    assert not list(config.JOBS_DIR.iterdir())
    time.sleep(1.15)
    assert not probe.exists()


def test_abrupt_worker_death_leaves_no_job_and_service_healthy(client, monkeypatch):
    original_spawn = asyncio.create_subprocess_exec

    async def kill_worker(*args, **kwargs):
        worker = await original_spawn(*args, **kwargs)
        worker.kill()
        return worker

    monkeypatch.setattr(execution.asyncio, "create_subprocess_exec", kill_worker)
    result = convert(client, "image.png", image_bytes(), "jpg")
    assert result.status_code == 503
    assert client.get("/health").status_code == 200
    assert not list(config.JOBS_DIR.iterdir())


def test_image_and_pdf_limits(client, monkeypatch):
    monkeypatch.setenv("MAX_IMAGE_PIXELS", "32")
    monkeypatch.setenv("MAX_PDF_PAGES", "1")
    assert convert(client, "image.png", image_bytes(), "jpg").status_code == 422
    assert client.post("/api/merge-pdf", files=[
        ("files", ("left.pdf", pdf_bytes(72))), ("files", ("right.pdf", pdf_bytes(72))),
    ]).status_code == 422
