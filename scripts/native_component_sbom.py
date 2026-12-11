"""Scan native identities attested by the exact-image runtime inventory."""
import argparse
import json
import re
from pathlib import Path


def component(name, vendor, product, raw, artifact, linkage):
    release = re.search(r"\d+(?:\.\d+)+|\A\d+\Z", raw)
    if release is None:
        raise ValueError(f"No release reported by {name}")
    version = release[0]
    purl = f"pkg:generic/{name}@{version}"
    return {"type": "library", "name": name, "version": version, "bom-ref": purl, "purl": purl,
            "cpe": f"cpe:2.3:a:{vendor}:{product}:{version}:*:*:*:*:*:*:*",
            "hashes": [{"alg": "SHA-256", "content": artifact["sha256"]}],
            "properties": [{"name": f"cat:{key}", "value": value} for key, value in
                           {"path": artifact["path"], "version-reported": raw, "linkage": linkage}.items()]}


def build(runtime, inventory):
    ffmpeg = component("ffmpeg", "ffmpeg", "ffmpeg",
                       runtime["ffmpeg"]["version"], inventory["engine_paths"]["/opt/ffmpeg/bin/ffmpeg"], "signed-source")
    ffmpeg.update(type="application", licenses=[{"license": {"id": "GPL-2.0-or-later"}}],
                  externalReferences=[{"type": "distribution", "url": f"https://ffmpeg.org/releases/ffmpeg-{ffmpeg['version']}.tar.xz",
                                       "hashes": [{"alg": "SHA-256", "content": runtime["source_sha256"]}]}])
    components = [ffmpeg, *(component(entry["name"], entry["vendor"], entry["product"], entry["version_reported"],
                                     entry["artifact"], entry["linkage"]) for entry in inventory["native_components"])]
    freetype, = (item for item in components if item["name"] == "freetype")
    archive = f"freetype-{freetype['version']}.tar.xz"
    freetype.update(licenses=[{"license": {"id": "FTL"}}],
                    externalReferences=[{"type": "distribution",
                                         "url": f"https://download.savannah.gnu.org/releases/freetype/{archive}",
                                         "hashes": [{"alg": "SHA-256", "content": inventory["freetype_source"][archive]["sha256"]}]}])
    if pdfium_evidence := inventory.get("pdfium"):
        pdfium, = (item for item in components if item["name"] == "pdfium")
        pdfium["pedigree"] = {"patches": [
            {"type": "security", "diff": {"url": f"https://pdfium.googlesource.com/pdfium.git/+/{fix}"},
             "resolves": [{"type": "security", "id": cve, "source": {"name": "CVE", "url": "https://www.cve.org"}}]}
            for cve, fix in pdfium_evidence["security_fixes"].items()
        ]}
        pdfium["properties"].append({"name": "cat:source-archive-sha256",
                                     "value": "a3624f6f0ac46a7e190969d405aa7a07dbc342baf69f81192487575bf64055a5"})
    metadata = {"properties": [{"name": f"cat:{key}", "value": inventory[key]} for key in ("revision", "manifest", "config", "machine")]}
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1, "metadata": metadata, "components": components}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ffmpeg", type=Path)
    parser.add_argument("inventory", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(json.loads(args.ffmpeg.read_text()), json.loads(args.inventory.read_text())), indent=2))
