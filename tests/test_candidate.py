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

from app.image_formats import ADVANCED_IMAGES
from app.registry import DIRECT_EDGES
from image_fixtures import advanced_sample, check_image_output
from app.formats import FORMATS, FORMAT_SPECS, IMAGE_OUTPUTS, VIDEO_OUTPUTS

BASE_URL = os.getenv("CONVERTATRON_SMOKE_URL")
CONTAINER = os.getenv("CONVERTATRON_SMOKE_CONTAINER")
pytestmark = pytest.mark.skipif(not BASE_URL or not CONTAINER, reason="Requires a running candidate container")
FIXTURES = "/tmp/qualification-fixtures"
TEXT = "Convert A Tron qualification"


def docker(*args, data=None):
    result = subprocess.run(["docker", "exec", "-i", CONTAINER, *args], input=data,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=True)
    return result.stdout


def save(name, contents):
    docker("python", "-c", "import sys; from pathlib import Path; Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
           f"{FIXTURES}/{name}", data=contents)


def load(name):
    return docker("python", "-c", "import sys; from pathlib import Path; sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())",
                  f"{FIXTURES}/{name}")


def convert(name, contents, output):
    response = httpx.post(f"{BASE_URL}/api/convert", files={"file": (name, contents)},
                          data={"output_format": output}, timeout=60)
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"].startswith("attachment;")
    return response.content


def make_document(kind, *, external=""):
    types = {"odt": "text", "ods": "spreadsheet", "odp": "presentation"}
    bodies = {
        "odt": f"<office:text><text:p>{TEXT}</text:p>{external}</office:text>",
        "ods": (f'<office:spreadsheet><table:table table:name="Fixture"><table:table-row>'
                f'<table:table-cell office:value-type="string"><text:p>{TEXT}</text:p></table:table-cell>'
                "</table:table-row></table:table></office:spreadsheet>"),
        "odp": (f'<office:presentation><draw:page draw:name="Slide">'
                '<draw:frame svg:x="1cm" svg:y="1cm" svg:width="18cm" svg:height="3cm">'
                f'<draw:text-box><text:p>{TEXT}</text:p></draw:text-box></draw:frame>'
                "</draw:page></office:presentation>"),
    }
    content = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
               'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
               'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
               'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
               'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
               'xmlns:xlink="http://www.w3.org/1999/xlink" office:version="1.3">'
               f"<office:body>{bodies[kind]}</office:body></office:document-content>")
    mime = f"application/vnd.oasis.opendocument.{types[kind]}"
    manifest = ('<?xml version="1.0" encoding="UTF-8"?>'
                '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" '
                'manifest:version="1.3">'
                f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{mime}"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                "</manifest:manifest>")
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as archive:
        archive.writestr("mimetype", mime)
        archive.writestr("content.xml", content)
        archive.writestr("META-INF/manifest.xml", manifest)
    return result.getvalue()


@pytest.fixture(scope="session")
def fixtures():
    docker("mkdir", "-p", FIXTURES)
    data = {}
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
    audio_codecs = {"flac": "flac", "mp3": "libmp3lame", "ogg": "libvorbis", "aac": "aac", "m4a": "aac"}
    video_codecs = {"mp4": ("libx264", "aac"), "mkv": ("libx264", "aac"), "mov": ("libx264", "aac"),
                    "webm": ("libvpx-vp9", "libopus"), "avi": ("mpeg4", "libmp3lame")}
    for slug, codec in audio_codecs.items():
        docker("ffmpeg", "-nostdin", "-v", "error", "-y", "-i", f"{FIXTURES}/sample.wav",
               "-c:a", codec, f"{FIXTURES}/sample.{slug}")
        data[slug] = load(f"sample.{slug}")
    for slug, (video, audio) in video_codecs.items():
        docker("ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1", "-f", "lavfi", "-i",
               "color=blue:s=64x48:r=10:d=0.5", "-i", f"{FIXTURES}/sample.wav", "-shortest",
               "-c:v", video, "-threads", "1", "-c:a", audio, f"{FIXTURES}/sample.{slug}")
        data[slug] = load(f"sample.{slug}")
    for kind in ("odt", "ods", "odp"):
        data[kind] = make_document(kind)
        save(f"sample.{kind}", data[kind])
    filter_names = {"doc": ("odt", "MS Word 97"), "docx": ("odt", "Office Open XML Text"),
                    "xls": ("ods", "MS Excel 97"), "xlsx": ("ods", "Calc MS Excel 2007 XML"),
                    "ppt": ("odp", "MS PowerPoint 97"), "pptx": ("odp", "Impress MS PowerPoint 2007 XML")}
    for slug, (source, filter_name) in filter_names.items():
        docker("env", f"HOME={FIXTURES}", "libreoffice", f"-env:UserInstallation=file://{FIXTURES}/lo",
               "--headless", "--convert-to", f"{slug}:{filter_name}", "--outdir", FIXTURES,
               f"{FIXTURES}/sample.{source}")
        data[slug] = load(f"sample.{slug}")
    return data


@pytest.mark.parametrize("edge", DIRECT_EDGES, ids=lambda edge: edge.id)
def test_every_direct_pair(fixtures, edge):
    spec = FORMATS[edge.source]
    output = edge.destination
    result = convert(f"sample.{spec.extensions[0]}", fixtures[spec.slug], output)
    if spec.category == "Images":
        check_image_output(result, spec.slug, output)
    elif output == "pdf":
        assert TEXT in " ".join(page.extract_text() for page in PdfReader(io.BytesIO(result)).pages)
    else:
        save(f"checked.{output}", result)
        probe = json.loads(docker("ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                                  f"{FIXTURES}/checked.{output}"))
        expected = "video" if output in VIDEO_OUTPUTS else "audio"
        assert probe["streams"][0]["codec_type"] == expected
        assert 0.2 <= float(probe["format"]["duration"]) <= 1.0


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
        self.wfile.write(b"local egress probe")
HTTPServer(("127.0.0.1", 18081), Probe).serve_forever()
"""
    probe = subprocess.Popen(["docker", "exec", "-i", CONTAINER, "python", "-c", server_code, marker],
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
        linked = make_document("odt", external=(
            '<text:p><draw:frame svg:width="1cm" svg:height="1cm">'
            f'<draw:image xlink:href="{target}/document" xlink:type="simple"/>'
            '</draw:frame></text:p>'
        ))
        assert TEXT in PdfReader(io.BytesIO(convert("linked.odt", linked, "pdf"))).pages[0].extract_text()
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
