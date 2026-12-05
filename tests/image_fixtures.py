"""Small image fixtures shared by legacy and retained qualification."""
from io import BytesIO

from PIL import Image

from app.image_formats import ADVANCED_IMAGES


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
    expected = descriptor.pillow if descriptor else {"jpg": "JPEG", "tiff": "TIFF"}.get(kind, kind.upper())
    with Image.open(BytesIO(raw)) as image:
        assert image.format == expected
        assert image.size == ((64, 64) if "ico" in {source, kind} else (64, 48))
        image.load()
        if kind == "ico":
            assert image.ico.sizes() == {(16, 16), (32, 32), (48, 48), (64, 64)}
            assert image.getpixel((0, 0))[3] == 0
        if kind in {"pbm", "pgm", "ppm"}:
            assert image.mode == {"pbm": "1", "pgm": "L", "ppm": "RGB"}[kind]
        if source in ADVANCED_IMAGES or kind in ADVANCED_IMAGES:
            before = {"pbm": (255, 255, 255), "pgm": (184, 184, 184)}.get(source, (24, 160, 72))
            if source == "png" and kind == "pbm":
                assert image.getpixel((32, 24)) in (0, 255)
            elif source == "png" and kind == "pgm":
                assert image.getpixel((32, 24)) == 109
            else:
                assert all(abs(actual - requested) <= 12
                           for actual, requested in zip(image.convert("RGB").getpixel((32, 24)), before))
