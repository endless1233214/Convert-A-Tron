"""Transfer a qualified OCI index without changing its manifests or layers."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from scripts.oci_release import INDEX, MANIFEST, read_blob, read_json, require

REPOSITORY = "endless1233214/Convert-A-Tron"
PRODUCTION = "ghcr.io/endless1233214/convert-a-tron"
MISSING_MANIFEST = re.compile(
    r'\breading manifest [^\r\n]+: (?:manifest unknown|name unknown)(?:: [^"\r\n]*)?"?[ \t]*$',
    re.IGNORECASE | re.MULTILINE,
)


def raw_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def validate_destination(image: str, rehearsal: bool, revision: str, *, update_latest: bool) -> None:
    require(re.fullmatch(r"[a-f0-9]{40}", revision) is not None, "Invalid release revision")
    if rehearsal:
        require(re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}/[a-z0-9][a-z0-9-]*", image) is not None,
                "Rehearsal requires a loopback registry")
        require(not update_latest, "Rehearsal never updates latest")
        return
    require(image == PRODUCTION, "Unexpected release registry")
    required = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": revision,
        "GITHUB_REPOSITORY_OWNER": "endless1233214",
        "GITHUB_ACTOR": "endless1233214",
        "GITHUB_TRIGGERING_ACTOR": "endless1233214",
        "RELEASE_APPROVED": "true",
    }
    require(all(os.getenv(key) == value for key, value in required.items()),
            "Explicit owner approval of this main revision is required")
    require(not update_latest or os.getenv("RELEASE_UPDATE_LATEST") == "true",
            "Owner approval to update latest is required")


def verify_layout(layout: Path, revision: str) -> tuple[str, list[dict]]:
    root = read_json(layout / "index.json")["manifests"]
    require(len(root) == 1 and root[0]["mediaType"] == INDEX, "Expected one OCI index")
    children = read_json(read_blob(layout, root[0]))["manifests"]
    require(len(children) == 2 and {item["platform"]["architecture"] for item in children} == {"amd64", "arm64"},
            "Expected both platform manifests")
    for child in children:
        require(child["mediaType"] == MANIFEST and child["platform"]["os"] == "linux", "Invalid platform manifest")
        manifest = read_json(read_blob(layout, child))
        config = read_json(read_blob(layout, manifest["config"]))
        require(config["config"]["Labels"]["org.opencontainers.image.revision"] == revision,
                "Image revision does not match source")
        require(config["architecture"] == child["platform"]["architecture"] and config["os"] == "linux",
                "Image configuration has the wrong platform")
        for layer in manifest["layers"]:
            read_blob(layout, layer)
    return root[0]["digest"], children


class Registry:
    def __init__(self, image: str, *, rehearsal: bool):
        self.image = image
        self.tls = "false" if rehearsal else "true"

    def read_manifest(self, reference: str) -> bytes | None:
        command = ["skopeo", "inspect", "--raw", f"--tls-verify={self.tls}", f"docker://{self.image}{reference}"]
        result = subprocess.run(command, capture_output=True, timeout=60)
        if result.returncode == 0:
            return result.stdout
        detail = result.stderr.decode(errors="replace")
        # Authentication, connectivity, and unexpected responses fail closed.
        if not re.search(r"unauthorized|authentication required|denied|forbidden", detail, re.IGNORECASE) and MISSING_MANIFEST.search(detail):
            return None
        raise RuntimeError(f"Could not verify registry manifest {reference}: {detail.strip()}")

    def copy_command(self, layout: Path, tag: str) -> list[str]:
        return ["skopeo", "copy", "--all", "--preserve-digests", "--retry-times", "2",
                f"--dest-tls-verify={self.tls}", f"oci:{layout}:release", f"docker://{self.image}:{tag}"]

    def require_manifest(self, reference: str, digest: str) -> bytes:
        data = self.read_manifest(reference)
        require(data is not None and raw_digest(data) == digest, f"Unexpected registry digest for {reference}")
        return data


def transfer(layout: Path, registry: Registry, revision: str, version: str, *, update_latest: bool = False):
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version) is not None, "Expected a version such as v0.3.1")
    digest, children = verify_layout(layout, revision)
    immutable = (version, f"sha-{revision}")

    def check_tag(tag: str) -> bytes | None:
        existing = registry.read_manifest(f":{tag}")
        require(existing is None or tag == "latest" or raw_digest(existing) == digest,
                f"Immutable tag {tag} already names a different digest")
        return existing

    # Check both immutable tags before uploading anything, then check again
    # immediately before each copy. Production CI serializes the authorized writer.
    for tag in immutable:
        check_tag(tag)
    for tag in (*immutable, *(("latest",) if update_latest else ())):
        existing = check_tag(tag)
        if existing is None or raw_digest(existing) != digest:
            subprocess.run(registry.copy_command(layout, tag), check=True, timeout=900)
        registry.require_manifest(f":{tag}", digest)
        print(f"Verified {registry.image}:{tag}@{digest}", flush=True)
    index = json.loads(registry.require_manifest(f"@{digest}", digest))
    require(index["manifests"] == children, "Registry platform descriptors changed")
    for child in children:
        registry.require_manifest(f"@{child['digest']}", child["digest"])
        print(f"Verified linux/{child['platform']['architecture']} {child['digest']}", flush=True)
    return digest, children


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout", type=Path)
    parser.add_argument("image")
    parser.add_argument("revision")
    parser.add_argument("version")
    parser.add_argument("--rehearsal", action="store_true")
    parser.add_argument("--update-latest", action="store_true")
    args = parser.parse_args()
    validate_destination(args.image, args.rehearsal, args.revision, update_latest=args.update_latest)
    transfer(args.layout, Registry(args.image, rehearsal=args.rehearsal), args.revision, args.version,
             update_latest=args.update_latest)


if __name__ == "__main__":
    main()
