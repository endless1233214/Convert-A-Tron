from __future__ import annotations

import errno
import io
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app import config, main, storage
from app.adapters.common import run
from app.jobs import Job
from app.worker_result import checked_fd, download, load_identification


def test_mount_parser_distinguishes_exact_and_nested():
    data = "12 1 8:3 / /data rw - ext4 /dev/loop1 rw\n13 12 8:4 / /data/a\\040b rw - tmpfs tmpfs rw"
    assert storage.mount_types(Path("/data"), data) == (["ext4"], True)
    assert storage.mount_types(Path("/data/a b"), data) == (["tmpfs"], False)
    assert storage.mount_types(Path("/data/a"), data) == ([], False)


def test_reservation_rejects_oversubscription_and_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SCRATCH_MODE", "disk")
    monkeypatch.setattr(config, "DISK_BUDGET_MB", 3)
    pool = storage.Storage()
    pool.resize(0, 2 * config.MIB)
    with pytest.raises(OSError) as denied:
        pool.resize(0, 2 * config.MIB)
    assert denied.value.errno == errno.ENOSPC
    assert pool.reserved == 2 * config.MIB
    pool.resize(2 * config.MIB, 0)
    pool.resize(0, 3 * config.MIB)
    pool.resize(3 * config.MIB, 0)
    assert pool.reserved == 0


@pytest.mark.parametrize(("message", "code"), [("No space left on device", errno.ENOSPC), ("Disk quota exceeded", errno.EDQUOT)])
def test_subprocess_error_normalization(message, code):
    # Split an engine diagnostic across reads; no parser fixture or user data.
    command = [sys.executable, "-c", f"import sys; sys.stderr.write('x'*4088+{message!r});sys.exit(1)"]
    with pytest.raises(OSError) as failure:
        run(command)
    assert failure.value.errno == code


def test_service_refuses_untrusted_paths_and_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path)
    canary = tmp_path / "outside"
    canary.write_bytes(b"private fixture")
    job = Job.create()
    try:
        path = job.path / "identification.json"
        path.symlink_to(canary)
        with pytest.raises(HTTPException, match="Invalid conversion worker result"):
            load_identification(job)
        path.unlink()
        path.write_text(json.dumps({"status": "identified", "format": ["png"], "characteristics": {}}))
        with pytest.raises(HTTPException, match="Invalid identification"):
            load_identification(job)
        out = job.path / "output.jpg"
        os.link(canary, out)
        with pytest.raises(HTTPException, match="Invalid conversion"):
            checked_fd(job, out.name, 100)
        out.unlink()
        os.mkfifo(out)
        with pytest.raises(HTTPException, match="Invalid conversion"):
            checked_fd(job, out.name, 100)
        out.unlink()
        out.write_bytes(b"not an image")
        with pytest.raises(HTTPException, match="does not match"):
            download(job, "jpg", "converted.jpg", {})
    finally:
        job.close()
    assert canary.read_bytes() == b"private fixture"


def test_disk_upload_goes_directly_to_job_instead_of_copying(tmp_path, monkeypatch):
    from app import uploads
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(config, "SCRATCH_MODE", "disk")
    # Use ordinary local disk for the multipart unit; the native disk test
    # separately verifies a real bounded mount and lifecycle.
    monkeypatch.setattr(storage.Storage, "start", lambda _: None)
    monkeypatch.setattr(uploads, "copy_upload", lambda *_: pytest.fail("Disk mode copied an entire upload"))
    data = io.BytesIO()
    Image.new("RGB", (12, 12)).save(data, "PNG")
    with TestClient(main.app) as client:
        response = client.post("/api/identify", files={"file": ("photo", data.getvalue())})
        token = response.json()["upload_token"]
        assert 0 < main.app.state.storage.reserved < 2 * config.MIB
        produced = client.post("/api/staged/convert", data={"upload_token": token, "output": "jpg"})
        assert produced.status_code == 200 and produced.content.startswith(b"\xff\xd8\xff")
        assert main.app.state.storage.reserved == 0
        assert list(config.JOBS_DIR.iterdir()) == []
