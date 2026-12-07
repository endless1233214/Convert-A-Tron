from __future__ import annotations

import errno
import io
import time
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from app import config, main, uploads
from app.adapters.archive_zip import MAX_ZIP_ENTRIES
from app.adapters.identification import identify
from app.archive_formats import ARCHIVES
from app.formats import FORMAT_SPECS
from app.media_formats import MEDIA
from app.image_formats import ADVANCED_IMAGES
from app.registry import DIRECT_EDGES, available_outputs, options_for
from app.staged import owner_cookie


def png_bytes():
    output = io.BytesIO()
    Image.new("RGB", (24, 12), "blue").save(output, "PNG")
    return output.getvalue()


def zip_bytes(*names):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name in names:
            archive.writestr(name, "")
    return output.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    with TestClient(main.app) as active:
        yield active
    assert list(config.JOBS_DIR.iterdir()) == []


def stage(client, filename="report.PDF", blob=None):
    return client.post("/api/identify", files={"file": (filename, png_bytes() if blob is None else blob, "text/plain")})


def headers(token, output="jpg"):
    return {"Authorization": "Bearer " + token, "X-Conversion-Output": output}


def test_graph_preserves_baseline_and_covers_distinct_image_pairs():
    legacy_images = {"jpg", "png", "webp", "bmp", "gif", "tiff"}
    baseline = {(source, output) for source in (*legacy_images, "heic") for output in legacy_images if source != output}
    baseline |= {(kind, "png") for kind in ADVANCED_IMAGES} | {("png", kind) for kind in ADVANCED_IMAGES}
    image_ids = {spec.slug for spec in FORMAT_SPECS if spec.category == "Images"}
    actual = {(edge.source, edge.destination) for edge in DIRECT_EDGES}
    assert len(image_ids) == 16 and len(baseline) == 54
    assert baseline <= actual
    assert sum(source not in image_ids and source not in MEDIA and source not in ARCHIVES
               for source, _ in actual) == 34
    assert sum(source in ARCHIVES for source, _ in actual) == 26
    legacy_audio = {"aac", "flac", "m4a", "mp3", "ogg", "wav"}
    legacy_video = {"avi", "mkv", "mov", "mp4", "webm"}
    assert {(source, target) for source in legacy_audio for target in legacy_audio - {source}} <= actual
    assert {(source, target) for source in legacy_video for target in (legacy_video | legacy_audio) - {source}} <= actual
    assert sum(source in MEDIA for source, _ in actual) == 254
    assert actual == {(spec.slug, output) for spec in FORMAT_SPECS for output in spec.outputs}
    assert {(source, output) for source, output in actual if source in image_ids} == {
        (source, output) for source in image_ids for output in image_ids if source != output or source == "tiff"
    }
    assert len({edge.id for edge in DIRECT_EDGES}) == len(DIRECT_EDGES) == 555
    assert all(edge.fidelity for edge in DIRECT_EDGES)


def test_identify_mismatch_and_convert_without_another_upload(client):
    response = stage(client)
    data = response.json()
    assert "no-store" == response.headers["cache-control"]
    assert data["format"] == "png" and data["warning"]
    assert data["characteristics"]["width"] == 24
    assert set(edge["destination"] for edge in data["options"]) == set(available_outputs("png"))
    entries = list(config.JOBS_DIR.iterdir())
    assert len(entries) == 1 and (entries[0] / "input-0.upload").read_bytes() == png_bytes()
    token = data["upload_token"]
    assert client.post("/api/staged/convert", headers=headers(token, "ogg")).status_code == 400
    reply = client.post("/api/staged/convert", headers=headers(token))
    assert reply.status_code == 200 and reply.headers["X-Convert-A-Tron-Warning"]
    with Image.open(io.BytesIO(reply.content)) as image:
        assert image.size == (24, 12) and image.format == "JPEG"
    assert client.post("/api/staged/convert", headers=headers(token)).status_code == 404
    assert not list(config.JOBS_DIR.iterdir())


@pytest.mark.parametrize("filename", ["extensionless", "UPPER.PNG", "nested/img.png"])
def test_extensionless_and_case_insensitive(client, filename):
    response = stage(client, filename)
    assert response.json()["format"] == "png" and response.json()["warning"] is None
    assert client.delete("/api/staged", headers=headers(response.json()["upload_token"])).status_code == 204


def test_token_is_owner_bound_and_storage_is_reclaimed(client):
    token = stage(client).json()["upload_token"]
    key = owner_cookie(token)
    owner = client.cookies.get(key)
    client.cookies.clear()
    assert client.post("/api/staged/convert", headers=headers(token)).status_code == 404
    assert client.delete("/api/staged", headers=headers(token)).status_code == 404
    assert client.get("/health").status_code == 200
    client.cookies.set(key, owner)
    assert client.delete("/api/staged", headers=headers(token)).status_code == 204
    assert stage(client).status_code == 200


def test_cookie_race_does_not_strand_either_upload(client):
    first = stage(client).json()["upload_token"]
    first_cookie = client.cookies.get(owner_cookie(first))
    # Model concurrent first requests with no prior owner cookie. The browser
    # later receives both Set-Cookie responses in an arbitrary order.
    client.cookies.clear()
    second = stage(client).json()["upload_token"]
    assert owner_cookie(first) != owner_cookie(second)
    client.cookies.set(owner_cookie(first), first_cookie, path="/api/staged")
    assert stage(client).status_code == 429
    assert client.post("/api/convert", files={"file": ("same.png", png_bytes())},
                       data={"output_format": "jpg"}).status_code == 200
    for token in (second, first):
        assert client.post("/api/staged/convert", data={"upload_token": token, "output": "jpg"}).status_code == 200
        assert client.post("/api/staged/convert", headers=headers(token)).status_code == 404


def test_expired_lease_is_deleted_and_frees_slot(client, monkeypatch):
    monkeypatch.setattr(config, "STAGED_UPLOAD_TTL_SECONDS", 1)
    token = stage(client).json()["upload_token"]
    deadline = time.monotonic() + 4
    while list(config.JOBS_DIR.iterdir()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert list(config.JOBS_DIR.iterdir()) == []
    assert client.post("/api/staged/convert", headers=headers(token)).status_code == 404
    assert stage(client).status_code == 200


def test_quota_error_releases_slot_and_partial_file(client, monkeypatch):
    def fail(upload, target):
        target.write_bytes(b"partial")
        raise OSError(errno.EDQUOT, "local fixture")
    with monkeypatch.context() as scoped:
        scoped.setattr(uploads, "copy_upload", fail)
        assert stage(client).status_code == 507
        assert not list(config.JOBS_DIR.iterdir())
    assert stage(client).status_code == 200


@pytest.mark.parametrize("content,expected", [
    (b"unknown bytes", "unknown"),
    (b"\x89PNG\r\n\x1a\n", "malformed"),
    (zip_bytes("[Content_Types].xml"), "unsupported"),
    (zip_bytes("xl/workbook.xml", "word/document.xml"), "ambiguous"),
    (zip_bytes(*[f"{i}/empty" for i in range(MAX_ZIP_ENTRIES + 1)]), "malformed"),
])
def test_non_convertible_content_is_not_retained(client, content, expected):
    data = stage(client, "does-not-matter.PNG", content).json()
    assert data["status"] == expected, data
    assert data["options"] == [] and "upload_token" not in data
    assert not list(config.JOBS_DIR.iterdir())


def test_encrypted_and_ordinary_pdf_explicitly_distinguished(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=100)
    target = tmp_path / "no-extension"
    writer.write(target)
    assert identify(target)["characteristics"] == {"pages": 1}
    writer.encrypt("benign-test-password")
    writer.write(target)
    assert identify(target)["status"] == "encrypted"
    assert all(edge.operation == "pdf-to-images" for edge in options_for("pdf", {}))


@pytest.mark.parametrize("geometry", [{"width": 8193}, {"height": 8193}, {"width": 4001, "height": 4000}])
def test_heic_unavailable_when_known_geometry_exceeds_limits(geometry):
    assert "heic" not in {edge.destination for edge in options_for("png", geometry)}
    assert "jpg" in {edge.destination for edge in options_for("png", geometry)}


def test_heic_remains_available_when_geometry_is_incomplete():
    assert "heic" in {edge.destination for edge in options_for("png", {"width": 4000})}
    assert "heic" in {edge.destination for edge in options_for("png", {"width": 4000, "height": 4000})}
