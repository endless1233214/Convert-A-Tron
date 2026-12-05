"""Small image fixtures shared by legacy and retained qualification."""
from io import BytesIO

from PIL import Image, ImageCms, ImageDraw

from pillow_heif import register_heif_opener

from app.image_formats import ADVANCED_IMAGES, heic_output_signature

register_heif_opener()


def advanced_sample(kind: str) -> bytes:
    mode = {"pbm": "1", "pgm": "L", "ppm": "RGB", "pcx": "RGB"}.get(kind, "RGBA")
    color = {"1": 255, "L": 184, "RGB": (24, 160, 72), "RGBA": (24, 160, 72, 255)}[mode]
    size = (64, 64) if kind == "ico" else (64, 48)
    image = Image.new(mode, size, color)
    if mode == "RGBA":
        image.putpixel((1, 20), (0, 0, 0, 0))
    data = BytesIO()
    settings = {"sizes": [(16, 16), (64, 64)]} if kind == "ico" else {}
    image.save(data, format=ADVANCED_IMAGES[kind].pillow, **settings)
    return data.getvalue()


def check_image_output(raw: bytes, source: str, kind: str) -> None:
    descriptor = ADVANCED_IMAGES.get(kind)
    expected = descriptor.pillow if descriptor else {"jpg": "JPEG", "tiff": "TIFF", "heic": "HEIF"}.get(kind, kind.upper())
    if kind == "heic":
        assert heic_output_signature(raw[:32])
    with Image.open(BytesIO(raw)) as image:
        assert image.format == expected
        assert image.size == ((64, 64) if "ico" in {source, kind} else (64, 48))
        image.load()
        assert getattr(image, "n_frames", 1) == 1
        if kind == "ico":
            assert image.ico.sizes() == {(16, 16), (32, 32), (48, 48), (64, 64)}
            if source != "ico":
                assert image.getpixel((0, 0))[3] == 0
        if kind in {"pbm", "pgm", "ppm"}:
            assert image.mode == {"pbm": "1", "pgm": "L", "ppm": "RGB"}[kind]
        before = {"pbm": (255, 255, 255), "pgm": (184, 184, 184)}.get(source, (24, 160, 72))
        center = image.convert("RGB").getpixel((32, 24))
        if kind == "pbm":
            assert center in {(0, 0, 0), (255, 255, 255)}
        elif kind == "pgm":
            expected_gray = Image.new("RGB", (1, 1), before).convert("L").getpixel((0, 0))
            assert abs(center[0] - expected_gray) <= 8
        else:
            assert all(abs(actual - requested) <= 14 for actual, requested in zip(center, before)), center


def image_bytes(image, format, **options):
    stream = BytesIO()
    image.save(stream, format, **options)
    return stream.getvalue()


def sequence_sample(kind, **overrides):
    if kind == "tiff":
        second = Image.new("I;16", (28, 44), 12009)
        first = Image.new("RGBA", (64, 48), (0, 0, 210, 100))
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        second.encoderinfo = {"icc_profile": None}
        return image_bytes(first, "TIFF", save_all=True, append_images=[second], icc_profile=profile)
    frames = [Image.new("RGBA", (64, 48), (0, 0, 0, 0)) for _ in range(3)]
    for frame, box, color in zip(frames, [(4, 4, 23, 23), (20, 12, 43, 30), (32, 20, 55, 40)],
                                 [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)]):
        ImageDraw.Draw(frame).rectangle(box, fill=color)
    settings = {"loop": 2, "duration": [40, 70, 110]}
    if kind == "gif":
        settings["disposal"] = [1, 3, 2]
    if kind == "png":
        settings.update(disposal=[0, 2, 0], blend=[0, 1, 1])
    if kind == "webp":
        settings.update(lossless=True, kmin=0, kmax=1)
    settings.update(overrides)
    return image_bytes(frames[0], kind.upper(), save_all=True, append_images=frames[1:], **settings)


def check_sequence_output(raw, source, kind, original):
    with Image.open(BytesIO(original)) as expected, Image.open(BytesIO(raw)) as actual:
        assert actual.format == kind.upper()
        assert actual.n_frames == expected.n_frames == (2 if source == "tiff" else 3)
        if source != "tiff":
            loop = expected.info.get("loop")
            if source == "gif":
                loop = 1 if loop is None else loop + 1 if loop else 0
            assert actual.info["loop"] == loop
        for index in range(expected.n_frames):
            expected.seek(index)
            actual.seek(index)
            assert expected.size == actual.size
            expected.load()
            actual.load()
            if source == "tiff":
                assert actual.mode == expected.mode
                assert actual.info.get("icc_profile") == expected.info.get("icc_profile")
                assert actual.tobytes() == expected.tobytes()
            else:
                assert actual.info["duration"] == expected.info["duration"]
                # Alpha and visible pixels must match the already-composited canvas.
                want, got = expected.convert("RGBA"), actual.convert("RGBA")
                assert got.getpixel((0, 0))[3] == 0
                if source in {"gif", "png"}:
                    assert got.getpixel((6, 6)) == (255, 0, 0, 255)
                if source == "gif" and index == 2:
                    assert got.getpixel((30, 15))[3] == 0
                for before, after in zip(want.get_flattened_data(), got.get_flattened_data()):
                    assert before[3] == after[3]
                    if before[3]:
                        assert before == after
