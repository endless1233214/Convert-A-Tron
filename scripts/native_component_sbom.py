"""Identify bundled, non-Ubuntu codecs using the candidate's runtime inventory."""
import argparse
import json
import re
from pathlib import Path


def version(text):
    match = re.search(r"\d+(?:\.\d+)+", text)
    if match is None:
        raise ValueError(f"No component version in {text!r}")
    return match[0]


def component(name, vendor, product, raw_version, kind="library"):
    release = version(raw_version)
    purl = f"pkg:generic/{name}@{release}"
    return {"type": kind, "name": name, "version": release, "bom-ref": purl, "purl": purl,
            "cpe": f"cpe:2.3:a:{vendor}:{product}:{release}:*:*:*:*:*:*:*"}


def build(runtime, images):
    features = images["native_features"]
    heif = images["heif"]
    ffmpeg = component("ffmpeg", "ffmpeg", "ffmpeg", runtime["ffmpeg"]["version"], "application")
    ffmpeg.update(
        licenses=[{"license": {"id": "GPL-2.0-or-later"}}],
        externalReferences=[{"type": "distribution", "url": f"https://ffmpeg.org/releases/ffmpeg-{ffmpeg['version']}.tar.xz",
                             "hashes": [{"alg": "SHA-256", "content": runtime["source_sha256"]}]}],
    )
    components = [
        ffmpeg,
        component("libheif", "struktur", "libheif", heif["libheif"]),
        component("libde265", "struktur", "libde265", heif["decoders"]["libde265"]),
        component("x265", "multicoreware", "x265", heif["encoders"]["x265"]),
        component("libavif", "aomedia", "libavif", features["avif"]),
        component("libwebp", "google", "libwebp", features["webp"]),
        component("libjpeg-turbo", "libjpeg-turbo", "libjpeg-turbo", features["libjpeg_turbo"]),
        component("openjpeg", "uclouvain", "openjpeg", features["jpg_2000"]),
        component("littlecms", "littlecms", "little_cms", features["littlecms2"]),
        component("libtiff", "libtiff", "libtiff", features["libtiff"]),
    ]
    if features.get("zlib_ng"):
        components.append(component("zlib-ng", "zlib-ng", "zlib-ng", features["zlib_ng"]))
    else:
        components.append(component("zlib", "zlib", "zlib", features["zlib"]))
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1, "components": components}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ffmpeg", type=Path)
    parser.add_argument("images", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(json.loads(args.ffmpeg.read_text()), json.loads(args.images.read_text())), indent=2))
