"""Fidelity and bounded rejection through the isolated legacy HTTP candidate."""
import io
import json
import struct

import pytest

from pillow_heif import from_pillow
from PIL import Image, ImageCms
import httpx

from test_candidate import BASE_URL, convert, pytestmark
from image_fixtures import check_sequence_output, sequence_sample
from app.image_formats import heic_output_signature
from app.image_options import SEQUENCE_FIDELITY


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


@pytest.mark.parametrize("source,destination", SEQUENCE_FIDELITY,
                         ids=[f"{source}.to.{destination}" for source, destination in SEQUENCE_FIDELITY])
def test_preserved_sequence(source, destination):
    original = sequence_sample(source)
    settings = {"preserve_sequence": True}
    if destination == "webp":
        settings["lossless"] = True
    response = request(f"sample.{source}", original, destination, json.dumps(settings))
    assert response.status_code == 200, response.text
    check_sequence_output(response.content, source, destination, original)


@pytest.mark.parametrize("loop", [0, None])
def test_gif_infinite_and_single_play(loop):
    sample = sequence_sample("gif", loop=loop) if loop is not None else sequence_sample("gif")
    if loop is None:
        start = sample.index(b"\x21\xff\x0bNETSCAPE2.0")
        sample = sample[:start] + sample[start + 19:]
    response = request("animated.gif", sample, "webp", '{"preserve_sequence":true,"lossless":true}')
    assert response.status_code == 200, response.text
    check_sequence_output(response.content, "gif", "webp", sample)


def test_heic_color_orientation_and_metadata():
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    orientation = Image.Exif()
    orientation[274] = 6
    orientation[270] = "Private description"
    original = image_bytes(Image.new("RGBA", (33, 48), (24, 160, 72, 40)), "PNG",
                           icc_profile=profile, exif=orientation)
    for quality, strip in ((1, True), (100, False)):
        response = request("oriented.png", original, "heic", json.dumps({"quality": quality, "strip_metadata": strip}))
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].split(";")[0] == "image/heic"
        assert heic_output_signature(response.content[:32])
        with Image.open(io.BytesIO(response.content)) as encoded:
            assert encoded.size == (48, 33) and encoded.n_frames == 1
            assert encoded.info["bit_depth"] == 8
            assert encoded.info.get("icc_profile") == (None if strip else profile)
            assert 270 not in encoded.getexif() and 274 not in encoded.getexif()
            assert abs(encoded.getpixel((0, 0))[-1] - 40) <= 2
        decoded = request("roundtrip.heic", response.content, "png", "")
        assert decoded.status_code == 200, decoded.text
        with Image.open(io.BytesIO(decoded.content)) as image:
            assert image.size == (48, 33) and image.mode == "RGBA"


def test_unsupported_sequence_options_and_poster():
    sample = sequence_sample("webp")
    assert request("sample.webp", sample, "gif", '{"preserve_sequence":true}').status_code == 400
    assert request("sample.webp", sample, "png", '{"preserve_sequence":true,"frame":1}').status_code == 400
    still = image_bytes(Image.new("RGB", (64, 48)), "PNG")
    assert request("still.png", still, "webp", '{"preserve_sequence":true}').status_code == 400
    poster = sequence_sample("png", default_image=True, duration=[70, 110], disposal=[0, 0], blend=[0, 0])
    assert request("poster.apng", poster, "webp", '{"preserve_sequence":true}').status_code == 400
    assert request("poster.apng", poster, "webp", '{"frame":1}').status_code == 200
    direct = request("sample.webp", sample, "png", "")
    assert direct.status_code == 200
    with Image.open(io.BytesIO(direct.content)) as image:
        assert image.n_frames == 1


def test_sequence_rejects_unrepresentable_delays():
    sample = sequence_sample("gif", duration=[0, 70, 110])
    assert request("short.gif", sample, "webp", '{"preserve_sequence":true}').status_code == 422


def test_sequence_frame_memory_limit():
    frames = [Image.new("RGB", (3072, 3072), color) for color in ("red", "blue")]
    original = image_bytes(frames[0], "PNG", save_all=True, append_images=frames[1:], duration=[40, 70])
    assert request("large.png", original, "webp", '{"preserve_sequence":true}').status_code == 422
    assert request("large.png", original, "webp", '{"frame":1}').status_code == 200


def test_cumulative_decoded_pixel_limit():
    frames = [Image.new("L", (5500, 5000), level) for level in (0, 80, 160)]
    sample = image_bytes(frames[0], "PNG", save_all=True, append_images=frames[1:], duration=40)
    response = request("large.apng", sample, "webp", '{"preserve_sequence":true}')
    assert response.status_code == 422
    assert "malformed" in response.json()["detail"].lower()


def test_oversized_heic_metadata_removal_and_conditional_advertising():
    oversized = Image.new("RGB", (4000, 4001), "blue")
    source = io.BytesIO()
    from_pillow(oversized).save(source)
    data = source.getvalue()
    with httpx.Client(base_url=BASE_URL, timeout=60) as client:
        probe = client.post("/api/identify", files={"file": ("oversized.heic", data)})
        assert probe.json()["format"] == "heic", probe.text
        assert client.delete("/api/staged", headers={"Authorization": "Bearer " + probe.json()["upload_token"]}).status_code == 204
        stripped = client.post("/api/strip-metadata", files={"file": ("oversized.heic", data)})
        assert stripped.status_code == 422, stripped.text
        png = io.BytesIO()
        oversized.save(png, "PNG")
        probe = client.post("/api/identify", files={"file": ("oversized.png", png.getvalue())})
        assert probe.json()["format"] == "png", probe.text
        assert "heic" not in {edge["destination"] for edge in probe.json()["options"]}
        assert client.delete("/api/staged", headers={"Authorization": "Bearer " + probe.json()["upload_token"]}).status_code == 204
