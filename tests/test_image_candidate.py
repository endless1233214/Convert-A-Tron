"""Fidelity and bounded rejection through the isolated legacy HTTP candidate."""
import io
import struct

from PIL import Image, ImageCms
import httpx

from test_candidate import BASE_URL, convert, pytestmark


def image_bytes(im, format, **options):
    stream = io.BytesIO()
    im.save(stream, format, **options)
    return stream.getvalue()


def request(source, data, output, options):
    return httpx.post(f"{BASE_URL}/api/convert", files={"file": (source, data)},
                      data={"output_format": output}, headers={"X-Conversion-Options": options}, timeout=30)


def test_profile_alpha_and_oriented_16_bit_grayscale():
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    data = image_bytes(Image.new("RGBA", (32, 24), (22, 60, 90, 40)), "PNG", icc_profile=profile)
    result = request("sample.gif", data, "webp", '{"lossless":true}')
    assert result.status_code == 200 and result.headers["X-Convert-A-Tron-Warning"]
    with Image.open(io.BytesIO(result.content)) as image:
        assert image.getpixel((4, 5)) == (22, 60, 90, 40)
        assert image.info["icc_profile"] == profile

    clean = request("sample.png", data, "webp", '{"lossless":true,"strip_metadata":true}')
    with Image.open(io.BytesIO(clean.content)) as image:
        assert image.getpixel((4, 5)) == (22, 60, 90, 40)
        assert "icc_profile" not in image.info

    gray = Image.new("I;16", (32, 24), 12009)
    orientation = Image.Exif()
    orientation[274] = 6
    data = image_bytes(gray, "TIFF", exif=orientation)
    out = convert("sample.tiff", data, "png")
    with Image.open(io.BytesIO(out)) as image:
        assert image.size == (24, 32) and image.getpixel((1, 1)) == 12009
        assert image.getexif().get(274) in (1, None)


def test_sequence_frame_selection_and_option_rejection():
    for suffix, format in (("gif", "GIF"), ("webp", "WEBP"), ("avif", "AVIF"), ("tiff", "TIFF")):
        first = Image.new("RGB", (32, 24), (220, 0, 0))
        second = Image.new("RGB", first.size, (0, 0, 220))
        data = image_bytes(first, format, save_all=True, append_images=[second], duration=100)
        out = request(f"sample.{suffix}", data, "png", '{"frame":1}')
        assert out.status_code == 200, out.text
        with Image.open(io.BytesIO(out.content)) as image:
            assert image.n_frames == 1
            red, _, blue = image.convert("RGB").getpixel((4, 5))
            assert red < 10 and blue > 200
        assert request(f"sample.{suffix}", data, "png", '{"frame":2}').status_code == 400
    assert request("sample.tiff", data, "webp", '{"quality":false}').status_code == 400
    assert request("sample.tiff", data, "webp", '{"quality":85,"lossless":true}').status_code == 400
    assert request("sample.tiff", data, "png", '{"quality":80}').status_code == 400


def test_advanced_alpha_and_cmyk_conversion():
    color = (42, 153, 73, 68)
    source = image_bytes(Image.new("RGBA", (64, 48), color), "PNG")
    for kind in ("avif", "jp2", "tga", "qoi"):
        advanced = convert("sample.png", source, kind)
        png = convert(f"sample.{kind}", advanced, "png")
        with Image.open(io.BytesIO(png)) as image:
            red, green, blue, alpha = image.getpixel((8, 8))
            assert alpha == 68
            tolerance = 6 if kind == "avif" else 0
            assert all(abs(actual - expected) <= tolerance
                       for actual, expected in zip((red, green, blue), color[:3]))

    cmyk = image_bytes(Image.new("CMYK", (24, 16), (255, 0, 0, 0)), "TIFF")
    converted = convert("sample.tiff", cmyk, "png")
    with Image.open(io.BytesIO(converted)) as image:
        assert image.mode == "RGB" and image.getpixel((5, 5)) == (0, 255, 255)


def test_native_netpbm_variants_and_unsigned_precision():
    samples = (
        ("pbm", b"P1\n2 2\n0 1\n1 0\n", 255),
        ("pgm", b"P5\n2 2\n65535\n" + struct.pack(">4H", 1009, 10000, 23000, 65535), 1009),
        ("ppm", b"P3\n2 2\n255\n10 20 30 40 50 60 70 80 90 99 99 99\n", (10, 20, 30)),
    )
    for kind, data, expected in samples:
        out = convert(f"sample.{kind}", data, "png")
        with Image.open(io.BytesIO(out)) as image:
            assert image.size == (2, 2) and image.getpixel((0, 0)) == expected


def test_rejects_truncation_dimensions_pixels_and_frame_limits():
    frames = [Image.new("RGB", (16, 16), (2 * i, i, 0)) for i in range(65)]
    sequence = image_bytes(frames[0], "GIF", save_all=True, append_images=frames[1:], duration=20)
    for data in (b"qoif", b"P5\n33000 1\n255\n", b"P6\n15000 16000\n255\n", sequence):
        result = request("untrusted.png", data, "png", "")
        assert result.status_code == 422, result.text
