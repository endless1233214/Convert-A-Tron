from __future__ import annotations

import warnings
from pathlib import Path
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from .. import config

register_heif_opener()
Image.MAX_IMAGE_PIXELS = config.MAX_IMAGE_PIXELS
warnings.filterwarnings("error", category=Image.DecompressionBombWarning)

IMAGE_WRITERS = {"jpg": "JPEG", "tiff": "TIFF"}
IMAGE_READERS = {**IMAGE_WRITERS, "heic": "HEIF"}

def open_image(source: Path, expected: str) -> Image.Image:
    image = Image.open(source, formats=[IMAGE_READERS.get(expected, expected.upper())])
    if image.width * image.height > config.MAX_IMAGE_PIXELS:
        image.close()
        raise ValueError("Image content or dimensions do not match the upload")
    return image


def convert_image(source: Path, destination: Path, output_format: str, *, input_format: str | None = None) -> None:
    with open_image(source, input_format or source.suffix[1:]) as original:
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
    with open_image(source, source.suffix[1:]) as original:
        clean = ImageOps.exif_transpose(original)
        transparency = clean.info.get("transparency")
        clean.info.clear()
        clean.getexif().clear()
        options = {"transparency": transparency} if transparency is not None else {}
        clean.save(destination, format=original.format, **options)

def convert(source: Path, destination: Path, input_format: str, output_format: str) -> None:
    convert_image(source, destination, output_format, input_format=input_format)
