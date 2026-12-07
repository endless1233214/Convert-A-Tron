from __future__ import annotations

import warnings
import zipfile
from pathlib import Path

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from pypdf import PdfReader, PdfWriter

from . import config
from .adapters import office
from .adapters.common import run
from .adapters.identification import identify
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
        output_type = IMAGE_WRITERS.get(output_format, output_format.upper())
        image.save(destination, format=output_type)
        with Image.open(destination, formats=[output_type]) as encoded:
            if encoded.size != image.size:
                raise ValueError("Unexpected image output geometry")
            encoded.verify()


def strip_image_metadata(source: Path, destination: Path) -> None:
    with open_image(source) as original:
        clean = ImageOps.exif_transpose(original)
        transparency = clean.info.get("transparency")
        clean.info.clear()
        clean.getexif().clear()
        if original.format == "HEIF" and (max(clean.size) > 8192 or clean.width * clean.height > 16_000_000):
            raise ValueError("HEIF metadata removal exceeds its encoder geometry limit")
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
            if reader.is_encrypted or len(writer.pages) + len(reader.pages) > config.MAX_PDF_PAGES:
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
        reader = PdfReader(handle)
        if reader.is_encrypted:
            raise ValueError("Encrypted PDF")
        count = len(reader.pages)
    if not 1 <= count <= config.MAX_PDF_PAGES:
        raise ValueError("PDF page limit")
    run(["pdftoppm", "-png", "-scale-to", str(MAX_RENDER_DIMENSION), "-l", str(count),
         str(source), str(destination.parent / "page")])
    pages = sorted(destination.parent.glob("page-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    if len(pages) != count or sum(page.stat().st_size for page in pages) > config.MAX_OUTPUT_MB * config.MIB:
        raise ValueError("Unexpected PDF rendering output")
    with zipfile.ZipFile(destination, "x") as archive:
        for page in pages:
            with Image.open(page, formats=["PNG"]) as rendered:
                rendered.verify()
            archive.write(page, page.name)


def office_to_pdf(source: Path, destination: Path, expected: str) -> None:
    found = identify(source)
    if found["status"] != "identified" or found["format"] != expected:
        raise ValueError("Office input did not pass the document policy")
    office.convert(source, destination, expected, "pdf")


def convert_media(source: Path, destination: Path, input_format: str, output_format: str) -> None:
    arguments = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
                 "-protocol_whitelist", "file,pipe", "-f", DEMUXERS.get(input_format, input_format),
                 "-max_alloc", str(128 * config.MIB), "-threads", "2", "-i", str(source),
                 "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn",
                 "-filter_threads", "1"]
    if input_format in AUDIO_OUTPUTS or output_format in AUDIO_OUTPUTS:
        codec = AUDIO_CODECS[output_format] if output_format in AUDIO_OUTPUTS else VIDEO_CODECS[output_format][1]
        arguments.extend(["-map", "0:a:0", "-vn", "-c:a", codec])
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
            office_to_pdf(source, destination, spec.slug)
        else:
            convert_media(source, destination, spec.slug, output)
    elif operation == "strip-metadata":
        strip_image_metadata(source, destination)
        with open_image(destination) as output_image:
            output_image.load()
    elif operation == "merge-pdf":
        files = sorted(job.glob("input-*.pdf"), key=lambda p: int(p.stem.split("-")[1]))
        merge_pdfs(files, destination)
    elif operation == "pdf-to-images":
        render_pdf(source, destination)
    else:
        raise ValueError("Unsupported operation")
    if not 0 < destination.stat().st_size <= config.MAX_OUTPUT_MB * config.MIB:
        raise ValueError("Output exceeds the configured size limit")
