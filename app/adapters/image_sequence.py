"""Bounded sequence conversion for the explicitly supported image routes."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from PIL import Image

from ..image_options import MAX_SEQUENCE_FRAME_BYTES, SEQUENCE_FIDELITY
from .image import check_geometry, frame_count, open_image, prepare_image


def animation_loop(image: Image.Image, kind: str) -> int:
    loop = image.info.get("loop")
    if kind == "gif":
        # The GIF extension stores repetitions after the first play.
        return 1 if loop is None else loop + 1 if loop else 0
    return loop if loop is not None else 1


def frame_duration(image: Image.Image) -> int:
    duration = image.info.get("duration", 0)
    if not 1 <= duration <= 65535 or duration != int(duration):
        raise ValueError("Preserving animation requires whole-millisecond delays from 1 to 65535")
    return int(duration)


def convert_sequence(source: Path, destination: Path, input_format: str, output_format: str, options: dict) -> None:
    if (input_format, output_format) not in SEQUENCE_FIDELITY:
        raise ValueError("Sequence preservation is unavailable for this conversion")

    animation = output_format != "tiff"
    frames: list[Image.Image] = []
    durations: list[int] = []
    alpha_digests: list[bytes] = []
    frame_bytes = 0
    with open_image(source, input_format) as original:
        if original.info.get("default_image"):
            raise ValueError("APNG with a separate default image cannot be preserved")
        loop = animation_loop(original, input_format) if animation else None
        if loop is not None and not 0 <= loop <= 65535:
            raise ValueError("Animation loop count exceeds supported bounds")
        count = frame_count(original, input_format)
        if count < 2:
            raise ValueError("Sequence preservation requires multiple frames or pages")

        for index in range(count):
            original.seek(index)
            check_geometry(original)
            # Pillow stores up to four bytes per pixel for the supported modes.
            frame_bytes += original.width * original.height * 4
            if frame_bytes > MAX_SEQUENCE_FRAME_BYTES:
                raise ValueError("Sequence exceeds its decoded frame memory budget")
            original.load()
            if animation:
                durations.append(frame_duration(original))
            frame, settings = prepare_image(original, input_format, output_format, options)
            if animation:
                frame = frame.convert("RGBA")
                alpha_digests.append(sha256(frame.getchannel("A").tobytes()).digest())
                if frames and frame.size != frames[0].size:
                    raise ValueError("Orientation produces inconsistent animation canvas sizes")
                if not frames:
                    animation_settings = settings
            else:
                # Write fresh, uncompressed TIFF pages with compatible ICC
                # profiles. Avoid copying arbitrary tags from the input.
                frame.info.clear()
                frame.getexif().clear()
                frame.encoderinfo = settings
            frames.append(frame)

    dimensions = [frame.size for frame in frames]
    if animation:
        settings = dict(animation_settings, duration=durations, loop=loop)
        if output_format == "png":
            settings.update(blend=0, disposal=0, default_image=False)
        else:
            # Keep alpha in the frame data even when the canvas background is
            # transparent. Optimized animation subrectangles can lose it.
            settings.update(background=(0, 0, 0, 0), kmin=0, kmax=1)
    else:
        settings = frames[0].encoderinfo
    frames[0].save(destination, format=output_format.upper(), save_all=True, append_images=frames[1:], **settings)
    frames.clear()
    validate_sequence(destination, output_format, dimensions, durations, loop, alpha_digests)


def validate_sequence(path: Path, kind: str, dimensions: list[tuple[int, int]],
                      durations: list[int], loop: int | None, alpha_digests: list[bytes]) -> None:
    with open_image(path, kind) as encoded:
        if (frame_count(encoded, kind) != len(dimensions)
                or (loop is not None and animation_loop(encoded, kind) != loop)):
            raise ValueError("Encoded sequence changed its frame count or loop count")
        for index, size in enumerate(dimensions):
            encoded.seek(index)
            if encoded.size != size:
                raise ValueError("Encoded sequence changed its geometry")
            encoded.load()
            if durations and frame_duration(encoded) != durations[index]:
                raise ValueError("Encoded sequence changed frame timing")
            if alpha_digests:
                alpha = encoded.convert("RGBA").getchannel("A")
                if sha256(alpha.tobytes()).digest() != alpha_digests[index]:
                    raise ValueError("Encoded animation changed frame transparency")
