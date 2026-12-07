"""Benign HTTP fixtures and output checks for the exact candidate running in Docker."""
from __future__ import annotations

import io
import json
import os
import subprocess
import time
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from PIL import Image
from pillow_heif import from_pillow
from pypdf import PdfReader, PdfWriter

from app.archive_formats import ARCHIVES
from app.image_formats import ADVANCED_IMAGES
from archive_fixtures import archive_inputs, check_archive_output, invalid_archives
from app.office_formats import OFFICE_FORMATS
from app.registry import DIRECT_EDGES
from media_fixtures import check_media_output, check_media_settings, media_inputs
from app.media_formats import MEDIA
from office_fixtures import SEED, TEXT, check_office_content, check_office_pdf, office_seed
from image_fixtures import advanced_sample, check_image_output
from app.formats import FORMATS, FORMAT_SPECS, IMAGE_OUTPUTS

BASE_URL = os.getenv("CONVERTATRON_SMOKE_URL")
CONTAINER = os.getenv("CONVERTATRON_SMOKE_CONTAINER")
pytestmark = pytest.mark.skipif(not BASE_URL or not CONTAINER, reason="Requires a running candidate container")
FIXTURES = "/tmp/qualification-fixtures"


def docker(*args, data=None):
    result = subprocess.run(["docker", "exec", "-i", CONTAINER, *args], input=data,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=True)
    return result.stdout


def save(name, contents):
    docker("python", "-c", "import sys; from pathlib import Path; Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
           f"{FIXTURES}/{name}", data=contents)


def office_convert(name, source, destination):
    filter_name = OFFICE_FORMATS[destination].filter
    docker("rm", "-f", f"{FIXTURES}/{name}.{destination}")
    docker("env", f"HOME={FIXTURES}", "libreoffice", f"-env:UserInstallation=file://{FIXTURES}/lo",
           "--headless", "--convert-to", f"{destination}:{filter_name}", "--outdir", FIXTURES,
           f"{FIXTURES}/{name}.{source}")
    return load(f"{name}.{destination}")


def load(name):
    return docker("python", "-c", "import sys; from pathlib import Path; sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())",
                  f"{FIXTURES}/{name}")


def convert(name, contents, output):
    response = httpx.post(f"{BASE_URL}/api/convert", files={"file": (name, contents)},
                          data={"output_format": output}, timeout=60)
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"].startswith("attachment;")
    return response.content


@pytest.fixture(scope="session")
def fixtures():
    docker("mkdir", "-p", FIXTURES)
    data = archive_inputs()
    image = Image.new("RGB", (64, 48), (24, 160, 72))
    formats = {"jpg": "JPEG", "tiff": "TIFF"}
    for slug in (kind for kind in IMAGE_OUTPUTS if kind not in ADVANCED_IMAGES):
        stream = io.BytesIO()
        if slug == "heic":
            from_pillow(image).save(stream)
        else:
            image.save(stream, formats.get(slug, slug.upper()))
        data[slug] = stream.getvalue()
    data.update({kind: advanced_sample(kind) for kind in ADVANCED_IMAGES})
    wav = io.BytesIO()
    with wave.open(wav, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(bytes(16000))
    save("sample.wav", wav.getvalue())
    data["wav"] = wav.getvalue()
    media_inputs(docker, FIXTURES)
    data.update({kind: load(f"sample.{kind}") for kind in MEDIA})
    for kind in SEED.values():
        data[kind] = office_seed(kind)
        save(f"sample.{kind}", data[kind])
    for slug, spec in OFFICE_FORMATS.items():
        if slug not in data:
            data[slug] = office_convert("sample", SEED[spec.family], slug)
    return data


@pytest.mark.parametrize("edge", DIRECT_EDGES, ids=lambda edge: edge.id)
def test_every_direct_pair(fixtures, edge):
    spec = FORMATS[edge.source]
    output = edge.destination
    result = convert(f"sample.{spec.extensions[0]}", fixtures[spec.slug], output)
    if spec.category == "Images":
        check_image_output(result, spec.slug, output)
    elif output in ARCHIVES:
        check_archive_output(result, output)
    elif output == "pdf":
        check_office_pdf(result, OFFICE_FORMATS[spec.slug].family)
    elif output in OFFICE_FORMATS:
        spec = OFFICE_FORMATS[output]
        canonical = SEED[spec.family]
        if output != canonical:
            save(f"readback.{output}", result)
            result = office_convert("readback", output, canonical)
        check_office_content(result, edge.source, output)
    else:
        save(f"checked.{output}", result)
        check_media_output(docker, f"{FIXTURES}/checked.{output}", output)


def test_archive_http_policy_and_typed_options():
    from app.archive_formats import output_suffix

    inputs = archive_inputs()
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        for name, (source, data) in invalid_archives().items():
            target = next(kind for kind, spec in ARCHIVES.items() if
                          kind != source and spec.stream == ARCHIVES[source].stream)
            response = client.post("/api/convert", files={"file": (f"{name}.bin", data)},
                                   data={"output_format": target})
            assert response.status_code == 422, (name, response.text)
            assert "content-disposition" not in response.headers
        found = client.post("/api/identify", files={"file": ("bundle.TAR.GZ", inputs["tgz"], "image/png")}).json()
        assert found["format"] == "tgz" and found["warning"] is None
        edge = next(item for item in found["options"] if item["destination"] == "zip")
        assert edge["archive_settings"]["compression_method"]["choices"] == ["deflate", "store"]
        for options in ({"compression_level": True}, {"compression_level": "3"},
                        {"compression_method": "store", "compression_level": 3}):
            rejected = client.post("/api/staged/convert", data={"upload_token": found["upload_token"], "output": "zip",
                                   "options": json.dumps(options)})
            assert rejected.status_code == 400
        response = client.post("/api/staged/convert", data={"upload_token": found["upload_token"], "output": "zip",
                               "options": '{"compression_method":"store"}'})
        assert response.status_code == 200 and 'filename="bundle.zip"' in response.headers["content-disposition"]
        check_archive_output(response.content, "zip", method=zipfile.ZIP_STORED)
        for target in ("tbz2", "txz"):
            response = client.post("/api/convert", files={"file": ("bundle.TAR.GZ", inputs["tgz"])},
                                   data={"output_format": output_suffix(target)},
                                   headers={"X-Conversion-Options": '{"compression_level":1}'})
            assert response.status_code == 200
            assert f'bundle.{output_suffix(target)}' in response.headers["content-disposition"]
            check_archive_output(response.content, target)


def test_media_options_and_tracks(fixtures):
    def with_options(name, output, options):
        response = httpx.post(f"{BASE_URL}/api/convert", files={"file": (name, load(name))},
                              headers={"X-Conversion-Options": json.dumps(options)},
                              data={"output_format": output}, timeout=60)
        assert response.status_code == 200, response.text
        return response.content

    check_media_settings(docker, save, with_options, FIXTURES)
    for bad in ("aiff", "ac3", "wma", "mpeg", "ts", "3gp", "flv", "asf"):
        response = httpx.post(f"{BASE_URL}/api/convert", files={"file": (f"cut.{bad}", fixtures[bad][:16])},
                              data={"output_format": "wav"}, timeout=60)
        assert response.status_code == 422, (bad, response.text)
    for name, output, options in (
        ("sample.mov", "webm", {"video_codec": "h264"}),
        ("sample.wav", "m4a", {"sample_depth": 24}),
        ("sample.wav", "flac", {"sample_depth": 32}),
        ("tracks.mp4", "mkv", {"audio_track": 2}),
        ("sample.wav", "m4a", {"audio_codec": "alac", "sample_depth": 32}),
    ):
        response = httpx.post(f"{BASE_URL}/api/convert", files={"file": (name, load(name))},
                              headers={"X-Conversion-Options": json.dumps(options)},
                              data={"output_format": output}, timeout=60)
        assert response.status_code == 400, response.text


@pytest.mark.parametrize("spec", FORMAT_SPECS, ids=lambda spec: spec.slug)
def test_every_supported_input_by_content(fixtures, spec):
    with httpx.Client(base_url=BASE_URL, timeout=40) as client:
        reply = client.post("/api/identify", files={"file": ("wrong.unrelated", fixtures[spec.slug], "text/plain")})
        assert reply.status_code == 200, reply.text
        data = reply.json()
        assert data["format"] == spec.slug and data["status"] == "identified", data
        assert data["warning"] and set(spec.outputs) == {edge["destination"] for edge in data["options"]}
        assert client.delete("/api/staged", headers={"Authorization": "Bearer " + data["upload_token"]}).status_code == 204


def test_video_without_audio_and_container_without_video(fixtures):
    docker("ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=blue:s=64x48:r=10:d=0.5",
           "-an", "-c:v", "libx264", "-threads", "1", f"{FIXTURES}/silent.mp4")
    docker("ffmpeg", "-nostdin", "-v", "error", "-y", "-i", f"{FIXTURES}/sample.wav",
           "-c:a", "aac", f"{FIXTURES}/audio-only.mp4")
    for fixture, expected, has_video, has_audio in (
        ("silent.mp4", "mp4", True, False), ("audio-only.mp4", "m4a", False, True),
    ):
        with httpx.Client(base_url=BASE_URL, timeout=40) as client:
            response = client.post("/api/identify", files={"file": ("extensionless", load(fixture))})
            data = response.json()
            assert data["format"] == expected, data
            assert data["characteristics"]["has_video"] is has_video
            assert data["characteristics"]["has_audio"] is has_audio
            out = data["options"][0]["destination"]
            headers = {"Authorization": "Bearer " + data["upload_token"], "X-Conversion-Output": "mp3" if has_video else "webm"}
            assert client.post("/api/staged/convert", headers=headers).status_code == 400
            headers["X-Conversion-Output"] = out
            assert client.post("/api/staged/convert", headers=headers).status_code == 200


def test_pdf_render_and_order():
    files = []
    for width in (72, 144):
        buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=width, height=72)
        writer.write(buffer)
        files.append(("files", ("same.pdf", buffer.getvalue())))
    merged = httpx.post(f"{BASE_URL}/api/merge-pdf", files=files, timeout=30)
    assert merged.status_code == 200, merged.text
    assert [float(page.mediabox.width) for page in PdfReader(io.BytesIO(merged.content)).pages] == [72, 144]
    rendered = httpx.post(f"{BASE_URL}/api/pdf-to-images", files={"file": ("merged.pdf", merged.content)}, timeout=30)
    assert rendered.status_code == 200, rendered.text
    with zipfile.ZipFile(io.BytesIO(rendered.content)) as archive:
        shapes = []
        for name in archive.namelist():
            with Image.open(io.BytesIO(archive.read(name))) as image:
                assert image.format == "PNG"
                image.load()
                shapes.append(image.size)
        assert len(shapes) == 2 and shapes[0][0] == shapes[0][1] and shapes[1][0] == 2 * shapes[1][1]


def test_concurrent_office(fixtures):
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = [executor.submit(convert, "same.docx", fixtures["docx"], "pdf") for _ in range(2)]
        assert httpx.get(f"{BASE_URL}/health", timeout=2).status_code == 200
        for item in pending:
            assert TEXT in PdfReader(io.BytesIO(item.result())).pages[0].extract_text()


def test_oversized_upload_and_job_cleanup(fixtures):
    response = httpx.post(
        f"{BASE_URL}/api/convert", files={"file": ("large.bmp", b"x" * (2 * 1024**2 + 1))},
        data={"output_format": "png"}, timeout=30,
    )
    assert response.status_code == 413, response.text
    for _ in range(30):
        if docker("python", "-c", "from pathlib import Path; print(len(list(Path('/data/jobs').iterdir())))").strip() == b"0":
            break
        time.sleep(0.1)
    else:
        pytest.fail("Job data remained after completed requests")


def test_worker_egress_from_server_with_inbound_http(fixtures):
    marker = f"{FIXTURES}/egress-requests"
    picture = io.BytesIO()
    Image.new("RGB", (19, 23), "magenta").save(picture, "PNG")
    save("linked-picture-canary.png", picture.getvalue())
    local_canary = f"{FIXTURES}/linked-picture-canary.png"
    server_code = """
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
class Probe(BaseHTTPRequestHandler):
    def do_GET(self):
        with Path(sys.argv[1]).open("a") as f:
            f.write(self.path + "\\n")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(Path(sys.argv[2]).read_bytes())
HTTPServer(("127.0.0.1", 18081), Probe).serve_forever()
"""
    probe = subprocess.Popen(["docker", "exec", "-i", CONTAINER, "python", "-c", server_code, marker, local_canary],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    target = "http://127.0.0.1:18081"
    try:
        for _ in range(30):
            try:
                docker("python", "-c", f'import urllib.request; urllib.request.urlopen("{target}/control", timeout=1).read()')
                break
            except subprocess.CalledProcessError:
                time.sleep(0.1)
        else:
            pytest.fail("Could not reach the local canary from the unfiltered process")
        # Exercise policy inheritance in a child as well as setup in the parent.
        docker("python", "-c",
               'from pathlib import Path; from app.isolation import configure_worker; import subprocess, sys; '
               'configure_worker(Path("/tmp/qualification-fixtures")); '
               'assert subprocess.run([sys.executable, "-c", sys.argv[1]], capture_output=True).returncode != 0',
               f'import urllib.request; urllib.request.urlopen("{target}/child", timeout=1)')
        def document(*, target=None):
            source = io.BytesIO(office_seed("odt"))
            rewritten = io.BytesIO()
            with zipfile.ZipFile(source) as before, zipfile.ZipFile(rewritten, "w") as after:
                for part in before.infolist():
                    raw = before.read(part)
                    if part.filename == "Pictures/sample.png":
                        raw = picture.getvalue()
                    if part.filename == "content.xml" and target is not None:
                        raw = raw.replace(b"Pictures/sample.png", target.encode())
                    after.writestr(part, raw)
            return rewritten.getvalue()

        def pdf_images(source):
            pdf = PdfReader(io.BytesIO(convert("linked.odt", source, "pdf")))
            assert TEXT in pdf.pages[0].extract_text()
            return [image.image.size for page in pdf.pages for image in page.images]

        assert (19, 23) in pdf_images(document())
        assert (19, 23) not in pdf_images(document(target=f"{target}/document"))
        assert (19, 23) not in pdf_images(document(target=f"file://{local_canary}"))
        playlist = f"#EXTM3U\n#EXTINF:1,\n{target}/media\n".encode()
        response = httpx.post(f"{BASE_URL}/api/convert", files={"file": ("fixture.mp4", playlist)},
                              data={"output_format": "webm"}, timeout=30)
        assert response.status_code == 422, response.text
        assert load("egress-requests").splitlines() == [b"/control"]
    finally:
        probe.terminate()
        probe.wait(timeout=5)


def test_worker_reads_own_files_and_cannot_access_peer_or_service():
    docker("python", "-c", r"""
import os, subprocess, sys, tempfile
from pathlib import Path
from app.config import DATA_DIR
with tempfile.TemporaryDirectory(dir=DATA_DIR) as own, tempfile.TemporaryDirectory(dir=DATA_DIR) as peer:
    p, q = Path(own), Path(peer)
    (p / "input").write_text("own")
    (q / "private-canary").write_text("peer")
    def is_service(entry):
        try:
            return entry.name.isdigit() and b"app.main:app" in (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            return False
    service = next(entry for entry in Path("/proc").iterdir() if is_service(entry))
    code = '''
from pathlib import Path
import os, sys
from app.isolation import configure_worker
own, peer, service = map(Path, sys.argv[1:])
configure_worker(own)
assert (own / "input").read_text() == "own"
(own / "output").write_text("allowed")
for canary in (peer / "private-canary", service / "environ"):
    try:
        canary.read_bytes()
    except PermissionError:
        pass
    else:
        raise AssertionError("Out-of-job read was allowed")
try:
    (peer / "forbidden").write_bytes(b"benign canary")
except PermissionError:
    pass
else:
    raise AssertionError("Out-of-job write was allowed")
'''
    subprocess.run([sys.executable, "-c", code, own, peer, service], check=True)
    assert (p / "output").read_text() == "allowed"
    assert (q / "private-canary").read_text() == "peer"
    assert not (q / "forbidden").exists()
""")


def test_runtime_reaps_an_orphaned_converter_child():
    launcher = (
        "import subprocess,sys; print(subprocess.Popen([sys.executable,'-c','import time; time.sleep(0.1)'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)"
    )
    pid = docker("python", "-c", launcher).decode().strip()
    assert pid.isdecimal()
    docker("python", "-c", """
from pathlib import Path
import sys, time
path = Path("/proc") / sys.argv[1]
for _ in range(50):
    if not path.exists():
        break
    time.sleep(0.05)
else:
    raise AssertionError("Orphaned process was not reaped")
""", pid)


def test_office_cross_family_and_corrupt_inputs_are_rejected(fixtures):
    for name, payload, output, status in (
        ("wrong.xlsx", fixtures["odt"], "ods", 400),
        ("bad.docx", b"PK\x03\x04broken", "odt", 422),
        ("wrong.txt", br"{\rtf1\ansi {\object placeholder}}", "docx", 422),
    ):
        reply = httpx.post(f"{BASE_URL}/api/convert", files={"file": (name, payload)},
                           data={"output_format": output}, timeout=30)
        assert reply.status_code == status, reply.text
