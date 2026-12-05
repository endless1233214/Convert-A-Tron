"""Synthetic fixtures for the actual retained-input conversion adapters."""
import hashlib
import io
import json
import os
import subprocess
import wave
import zipfile
from pathlib import Path

from PIL import Image
from pypdf import PdfWriter

from app.supervision import Attempt, Outcome


def odt() -> bytes:
    folder = io.BytesIO()
    with zipfile.ZipFile(folder, "w") as out:
        out.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        out.writestr("content.xml", """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" office:version="1.2">
<office:body><office:text><text:p>Retained input fixture</text:p></office:text></office:body>
</office:document-content>""")
        out.writestr("META-INF/manifest.xml", """<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">
<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>
<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
</manifest:manifest>""")
    return folder.getvalue()


def exercise(data: Path, lifetime) -> None:
    canonical = data / "retained-fixtures"
    canonical.mkdir(mode=0o700)
    cover = canonical / "image"
    Image.new("RGB", (64, 32), "green").save(cover, format="PNG")
    audio = canonical / "audio"
    with wave.open(str(audio), "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        writer.writeframes(bytes(16000))
    video = canonical / "video"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                    "color=blue:s=64x48:r=10:d=0.5", "-f", "mp4", "-c:v", "libx264",
                    "-threads", "1", str(video)], check=True)
    office = canonical / "office"
    office.write_bytes(odt())
    pdf = canonical / "pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=144, height=144)
    with pdf.open("wb") as stream:
        writer.write(stream)

    for source, fmt, output, operation in ((cover, "png", "jpg", "convert"),
            (audio, "wav", "flac", "convert"), (video, "mp4", "webm", "convert"),
            (office, "odt", "pdf", "convert"), (pdf, "pdf", "zip", "pdf-to-images")):
        source.chmod(0o400)
        snapshot = source.read_bytes()
        before = source.stat()
        probe = Attempt.create(data / f"{fmt}-identify", source).start(
            lifetime, "app.retained_worker:run", 15, arguments=("identify", fmt, "json")).wait()
        assert probe.outcome is Outcome.SUCCESS, (fmt, "identify", probe.outcome)
        actual = json.loads((probe.attempt.path / "identification.json").read_bytes())
        assert actual["status"] == "identified" and actual["format"] == fmt, actual
        finished = Attempt.create(data / f"{fmt}-convert", source).start(
            lifetime, "app.retained_worker:run", 30, arguments=(operation, fmt, output)).wait()
        assert finished.outcome is Outcome.SUCCESS, (fmt, output, finished.outcome)
        with finished.verified_result(output) as (fd, size, digest):
            with os.fdopen(os.dup(fd), "rb") as result:
                assert hashlib.file_digest(result, "sha256").hexdigest() == digest
            assert size > 0
        assert source.read_bytes() == snapshot and source.stat().st_ctime_ns == before.st_ctime_ns
        print(f"PASS retained {fmt} identification and {output} conversion", flush=True)
