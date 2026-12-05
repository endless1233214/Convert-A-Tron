"""Exercise native wheel codecs with benign in-memory round trips."""
import io
import json
import platform

from PIL import Image, features
from pillow_heif import libheif_info, register_heif_opener

from app.image_formats import heic_output_signature

register_heif_opener()
report = {
    "machine": platform.machine(),
    "pillow": Image.__version__,
    "native_features": {name: features.version(name) for name in features.get_supported()},
    "heif": libheif_info(),
    "roundtrips": {},
}
for kind, mode in (("AVIF", "RGBA"), ("HEIF", "RGBA"), ("ICO", "RGBA"), ("TGA", "RGBA"),
                   ("JPEG2000", "RGBA"), ("PCX", "RGB"), ("PBM", "1"), ("PGM", "L"),
                   ("PPM", "RGB"), ("QOI", "RGBA"), ("SGI", "RGB"), ("DDS", "RGBA")):
    image = Image.new(mode, (64, 48), 1)
    data = io.BytesIO()
    try:
        settings = {"quality": 80, "chroma": "420"} if kind == "HEIF" else {}
        image.save(data, format="PPM" if kind in {"PBM", "PGM"} else kind, **settings)
    except (OSError, ValueError, KeyError) as exc:
        report["roundtrips"][kind] = {"encode": False, "error": str(exc)}
        continue
    try:
        with Image.open(data) as result:
            result.load()
            report["roundtrips"][kind] = {
                "encode": True, "decode": True, "format": result.format,
                "size": result.size, "mode": result.mode, "prefix": data.getvalue()[:16].hex(),
            }
    except (OSError, ValueError) as exc:
        report["roundtrips"][kind] = {"encode": True, "decode": False, "error": str(exc)}

for kind in ("AVIF", "GIF", "PNG", "WEBP", "TIFF"):
    output = io.BytesIO()
    image = Image.new("RGB", (64, 48), "red")
    image.save(output, kind, save_all=True, append_images=[Image.new("RGB", image.size, "blue")], duration=100)
    with Image.open(output) as frames:
        frames.seek(1)
        frames.load()
        report["roundtrips"][f"{kind}_sequence"] = {"frames": frames.n_frames, "second_pixel": frames.getpixel((0, 0))}
heic = report["roundtrips"]["HEIF"]
assert heic.get("encode") and heic.get("decode") and heic["mode"] == "RGBA"
assert heic_output_signature(bytes.fromhex(heic["prefix"]))
assert tuple(map(int, report["heif"]["libheif"].split("."))) >= (1, 23, 7)
assert report["heif"]["HEIF"] and "x265" in report["heif"]["encoders"]
print(json.dumps(report, indent=2))
