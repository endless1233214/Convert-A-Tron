from __future__ import annotations

import io
import warnings
from contextlib import contextmanager, nullcontext
from pathlib import Path

from PIL import Image, ImageCms, ImageOps
from pillow_heif import register_heif_opener

from .. import config
from ..image_formats import ADVANCED_IMAGES, heic_geometry_allowed, heic_output_signature
from ..image_options import MAX_IMAGE_FRAMES, MAX_SEQUENCE_PIXELS

register_heif_opener()
Image.MAX_IMAGE_PIXELS = config.MAX_IMAGE_PIXELS
warnings.filterwarnings("error", category=Image.DecompressionBombWarning)

IMAGE_WRITERS = {"jpg": "JPEG", "tiff": "TIFF", "heic": "HEIF", **{kind: spec.pillow for kind, spec in ADVANCED_IMAGES.items()}}
ICC_OUTPUTS = {"jpg", "png", "webp", "tiff", "avif", "heic"}
ICC_MODES = {"L": b"GRAY", "RGB": b"RGB ", "CMYK": b"CMYK"}
HEIC_SETTINGS = {"chroma": "420", "enc_params": {"x265:pools": "none", "x265:frame-threads": "1"}}


def check_geometry(image: Image.Image) -> None:
    if (not 0 < image.width * image.height <= config.MAX_IMAGE_PIXELS
            or max(image.size) > 32768):
        raise ValueError("Image dimensions exceed the configured limits")


@contextmanager
def open_image(source: Path, expected: str):
    # A file object avoids Pillow's mmap path for raw TIFF tiles. That path
    # can map 16-bit pixels using already rotated dimensions.
    with source.open("rb") if expected == "tiff" else nullcontext(source) as input_file:
        with Image.open(input_file, formats=[IMAGE_WRITERS.get(expected, expected.upper())]) as image:
            check_geometry(image)
            yield image


def frame_count(image: Image.Image, kind: str) -> int:
    if kind in {"gif", "tiff", "heic"}:
        # GIF and TIFF count by seeking. Check each canvas before the next
        # seek can decode it. HEIF collections may have different image sizes.
        pixels = 0
        for index in range(MAX_IMAGE_FRAMES + 1):
            try:
                image.seek(index)
            except EOFError:
                return index
            if index == MAX_IMAGE_FRAMES:
                break
            check_geometry(image)
            pixels += image.width * image.height
            if index and pixels > MAX_SEQUENCE_PIXELS:
                raise ValueError("Cumulative image dimensions exceed the sequence limit")
        raise ValueError("Too many image frames or pages")
    frames = getattr(image, "n_frames", 1)
    if not 1 <= frames <= MAX_IMAGE_FRAMES:
        raise ValueError("Too many image frames or pages")
    if frames > 1 and frames * image.width * image.height > MAX_SEQUENCE_PIXELS:
        raise ValueError("Cumulative image dimensions exceed the sequence limit")
    return frames


def flatten(image: Image.Image, color: str) -> Image.Image:
    rgba = image.convert("RGBA")
    background = Image.new("RGB", image.size, color)
    background.paste(rgba, mask=rgba.getchannel("A"))
    return background


def icon_sizes(side: int) -> list[tuple[int, int]]:
    return [(size, size) for size in (16, 32, 48, 64, 128, 256) if size <= side]


def prepare_icon(image: Image.Image) -> Image.Image:
    side = max(16, min(256, max(image.size)))
    # Use the largest embedded size for the master, retaining the source aspect ratio.
    side = icon_sizes(side)[-1][0]
    picture = image.convert("RGBA")
    picture.thumbnail((side, side), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (side, side))
    canvas.paste(picture, ((side - picture.width) // 2, (side - picture.height) // 2))
    return canvas


def color_mode(mode: str) -> str:
    if mode in {"L", "LA", "1", "F"} or mode.startswith("I"):
        return "L"
    return "CMYK" if mode == "CMYK" else "RGB"


def prepare_image(original: Image.Image, input_format: str, output_format: str,
                  options: dict) -> tuple[Image.Image, dict]:
    image = ImageOps.exif_transpose(original)
    profile = image.info.get("icc_profile")
    source_mode = color_mode(image.mode)
    if source_mode == "CMYK" and output_format != "tiff" and isinstance(profile, bytes) and len(profile) <= config.MIB:
        try:
            srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
            image = ImageCms.profileToProfile(image, io.BytesIO(profile), srgb, outputMode="RGB")
            profile, source_mode = srgb.tobytes(), "RGB"
        except (ImageCms.PyCMSError, OSError, ValueError):
            profile = None

    unsigned_gray = image.mode.startswith("I;16") or (input_format == "pgm" and image.mode == "I")
    if unsigned_gray and output_format not in {"png", "tiff"}:
        image = image.convert("I").point(lambda value: value / 257).convert("L")

    if output_format == "jpg" and (image.mode not in {"RGB", "L"} or "transparency" in image.info):
        image = flatten(image, options.get("background", "white"))
    elif output_format in {"pcx", "pbm", "pgm", "ppm"}:
        mode = {"pcx": "RGB", "pbm": "1", "pgm": "L", "ppm": "RGB"}[output_format]
        image = flatten(image, options.get("background", "white")).convert(mode)
    elif output_format == "ico":
        image = prepare_icon(image)
    elif output_format in {"avif", "qoi", "tga", "jp2", "webp", "heic"}:
        alpha = "A" in image.getbands() or "transparency" in image.info
        image = image.convert("RGBA" if alpha else "RGB")
    elif output_format == "tiff" and "transparency" in image.info:
        image = image.convert("RGBA")
    elif output_format in {"png", "bmp", "gif"}:
        modes = {"1", "L", "P", "RGB", "RGBA"}
        if output_format == "png":
            modes |= {"LA", "I;16"}
            if image.mode in {"I;16B", "I;16L"} or (input_format == "pgm" and image.mode == "I"):
                # Pillow decodes high-precision PGM samples into 32-bit integers.
                image = image.convert("I;16")
        if image.mode not in modes:
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")

    settings = {key: options[key] for key in ("quality", "lossless") if key in options}
    if output_format == "ico":
        settings["sizes"] = icon_sizes(image.width)
    if output_format == "avif":
        settings["max_threads"] = 2

    if output_format == "heic":
        settings.setdefault("quality", 80)
        settings.update(HEIC_SETTINGS)

    transparency = image.info.get("transparency") if image.mode in {"P", "L", "RGB"} else None
    if options.get("strip_metadata"):
        image.info.clear()
        image.getexif().clear()
        if transparency is not None and output_format in {"png", "gif"}:
            settings["transparency"] = transparency
    elif output_format in ICC_OUTPUTS:
        target_mode = color_mode(image.mode)
        compatible = (isinstance(profile, bytes) and len(profile) <= config.MIB and source_mode == target_mode
                      and profile[16:20] == ICC_MODES[target_mode])
        settings["icc_profile"] = profile if compatible else None

    if output_format == "heic":
        image.info.clear()
        image.getexif().clear()
    return image, settings


def convert_image(source: Path, destination: Path, output_format: str, *, input_format: str,
                  options: dict) -> tuple[int, int]:
    with open_image(source, input_format) as original:
        original.seek(options.get("frame", 0))
        check_geometry(original)
        if output_format == "heic" and not heic_geometry_allowed(*original.size):
            raise ValueError("HEIC encoding exceeds its geometry limit")
        image, settings = prepare_image(original, input_format, output_format, options)
        image.save(destination, format=IMAGE_WRITERS.get(output_format, output_format.upper()), **settings)
        return image.size


def validate_image(path: Path, kind: str, dimensions: tuple[int, int]) -> None:
    if kind == "heic":
        with path.open("rb") as encoded:
            if not heic_output_signature(encoded.read(32)):
                raise ValueError("Expected a HEVC-coded HEIC still")
    with open_image(path, kind) as result:
        if result.size != dimensions or getattr(result, "n_frames", 1) != 1:
            raise ValueError("Image output geometry or frame count did not match")
        result.load()
        if kind == "heic" and result.info.get("bit_depth") != 8:
            raise ValueError("Unexpected HEIC bit depth")
        if kind == "ico":
            sizes = set(icon_sizes(result.width))
            if result.ico.sizes() != sizes:
                raise ValueError("Icon output is missing an expected resolution")
            for size in sizes:
                result.ico.getimage(size).load()


def strip_image_metadata(source: Path, destination: Path) -> None:
    if destination.suffix == ".heic":
        dimensions = convert_image(source, destination, "heic", input_format="heic",
                                   options={"strip_metadata": True})
        validate_image(destination, "heic", dimensions)
        return
    with open_image(source, source.suffix[1:]) as original:
        clean = ImageOps.exif_transpose(original)
        transparency = clean.info.get("transparency")
        clean.info.clear()
        clean.getexif().clear()
        options = {"transparency": transparency} if transparency is not None else {}
        clean.save(destination, format=original.format, **options)


def convert(source: Path, destination: Path, input_format: str, output_format: str, *, options: dict) -> None:
    if options.get("preserve_sequence"):
        from .image_sequence import convert_sequence
        convert_sequence(source, destination, input_format, output_format, options)
        return
    dimensions = convert_image(source, destination, output_format, input_format=input_format, options=options)
    validate_image(destination, output_format, dimensions)
