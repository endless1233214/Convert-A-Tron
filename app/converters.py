from __future__ import annotations

import subprocess
import warnings
import zipfile
from pathlib import Path

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from pypdf import PdfReader, PdfWriter

from . import config
from .formats import AUDIO_OUTPUTS, INPUT_FORMATS, conversion_for

register_heif_opener()
Image.MAX_IMAGE_PIXELS = config.MAX_IMAGE_PIXELS
warnings.filterwarnings("error", category=Image.DecompressionBombWarning)

IMAGE_WRITERS = {"jpg": "JPEG", "tiff": "TIFF"}
IMAGE_READERS = {**IMAGE_WRITERS, "heic": "HEIF"}
DEMUXERS = {"m4a": "mov", "mp4": "mov", "mov": "mov", "mkv": "matroska", "webm": "matroska"}
AUDIO_CODECS = {"mp3": "libmp3lame", "wav": "pcm_s16le", "flac": "flac",
                "ogg": "libvorbis", "m4a": "aac", "aac": "aac"}
VIDEO_CODECS = {"mp4": ("libx264", "aac"), "mov": ("libx264", "aac"),
                "mkv": ("libx264", "aac"), "webm": ("libvpx-vp9", "libopus"),
                "avi": ("mpeg4", "libmp3lame")}
MAX_RENDER_DIMENSION = 1800


def run(command: list[str]) -> None:
    # The parent owns wall-clock timeout and kills the worker's process group.
    subprocess.run(command, check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_image(source: Path) -> Image.Image:
    expected = INPUT_FORMATS[source.suffix[1:]].slug
    image = Image.open(source, formats=[IMAGE_READERS.get(expected, expected.upper())])
    if image.width * image.height > config.MAX_IMAGE_PIXELS:
        image.close()
        raise ValueError("Image content or dimensions do not match the upload")
    return image


def convert_image(source: Path, destination: Path, output_format: str) -> None:
    with open_image(source) as original:
        image = ImageOps.exif_transpose(original)
        if output_format == "jpg" and image.mode not in {"RGB", "L"}:
            rgba = image.convert("RGBA")
            background = Image.new("RGB", image.size, "white")
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        elif output_format in {"png", "bmp", "gif", "webp"} and image.mode not in {"1", "L", "P", "RGB", "RGBA"}:
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        image.save(destination, format=IMAGE_WRITERS.get(output_format, output_format.upper()))


def strip_image_metadata(source: Path, destination: Path) -> None:
    with open_image(source) as original:
        clean = ImageOps.exif_transpose(original)
        transparency = clean.info.get("transparency")
        clean.info.clear()
        clean.getexif().clear()
        options = {"transparency": transparency} if transparency is not None else {}
        clean.save(destination, format=original.format, **options)


def merge_pdfs(sources: list[Path], destination: Path) -> None:
    writer = PdfWriter()
    with_sources = []
    try:
        for source in sources:
            handle = source.open("rb")
            with_sources.append(handle)
            reader = PdfReader(handle)
            if len(writer.pages) + len(reader.pages) > config.MAX_PDF_PAGES:
                raise ValueError("PDF page limit")
            for page in reader.pages:
                writer.add_page(page)
        with destination.open("xb") as output:
            writer.write(output)
    finally:
        for handle in with_sources:
            handle.close()


def render_pdf(source: Path, destination: Path) -> None:
    with source.open("rb") as handle:
        count = len(PdfReader(handle).pages)
    if not 1 <= count <= config.MAX_PDF_PAGES:
        raise ValueError("PDF page limit")
    run(["pdftoppm", "-png", "-scale-to", str(MAX_RENDER_DIMENSION), "-l", str(count),
         str(source), str(destination.parent / "page")])
    pages = sorted(destination.parent.glob("page-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    if len(pages) != count or sum(page.stat().st_size for page in pages) > config.MAX_OUTPUT_MB * config.MIB:
        raise ValueError("Unexpected PDF rendering output")
    with zipfile.ZipFile(destination, "x") as archive:
        for page in pages:
            archive.write(page, page.name)


def office_to_pdf(source: Path, destination: Path) -> None:
    profile = source.parent / "office-profile"
    user = profile / "user"
    user.mkdir(parents=True)
    (user / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
        '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
        '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
        '</item></oor:items>', encoding="utf-8",
    )
    run(["libreoffice", f"-env:UserInstallation={profile.as_uri()}", "--headless",
         "--nologo", "--nodefault", "--norestore", "--convert-to", "pdf", "--outdir",
         str(destination.parent), str(source)])
    source.with_suffix(".pdf").rename(destination)
    with destination.open("rb") as handle:
        if not 1 <= len(PdfReader(handle).pages) <= config.MAX_PDF_PAGES:
            raise ValueError("PDF page limit")


def convert_media(source: Path, destination: Path, input_format: str, output_format: str) -> None:
    arguments = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
                 "-protocol_whitelist", "file,pipe", "-f", DEMUXERS.get(input_format, input_format),
                 "-max_alloc", str(128 * config.MIB), "-threads", "2", "-i", str(source),
                 "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn",
                 "-filter_threads", "1"]
    if output_format in AUDIO_OUTPUTS:
        arguments.extend(["-map", "0:a:0", "-vn", "-c:a", AUDIO_CODECS[output_format]])
    else:
        video, audio = VIDEO_CODECS[output_format]
        arguments.extend(["-map", "0:V:0", "-map", "0:a:0?", "-c:v", video, "-pix_fmt",
                          "yuv420p", "-threads", "2", "-c:a", audio])
    run([*arguments, str(destination)])


def run_operation(operation: str, job: Path, extension: str, output: str) -> None:
    source = job / f"input-0.{extension}"
    destination = job / f"output.{output}"
    if operation == "convert":
        spec, output = conversion_for(extension, output)
        if spec.category == "Images":
            convert_image(source, destination, output)
        elif spec.category == "Documents":
            office_to_pdf(source, destination)
        else:
            convert_media(source, destination, spec.slug, output)
    elif operation == "strip-metadata":
        strip_image_metadata(source, destination)
    elif operation == "merge-pdf":
        files = sorted(job.glob("input-*.pdf"), key=lambda p: int(p.stem.split("-")[1]))
        merge_pdfs(files, destination)
    elif operation == "pdf-to-images":
        render_pdf(source, destination)
    else:
        raise ValueError("Unsupported operation")
    if not 0 < destination.stat().st_size <= config.MAX_OUTPUT_MB * config.MIB:
        raise ValueError("Output exceeds the configured size limit")
