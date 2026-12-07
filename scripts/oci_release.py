"""Bind test evidence and OCI blobs to the source revision before publication."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tarfile
from pathlib import Path

INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
ARCHES = ("amd64", "arm64")
REVISION_LABEL = "org.opencontainers.image.revision"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def file_hash(path: Path) -> str:
    with path.open("rb") as handle:
        return "sha256:" + hashlib.file_digest(handle, "sha256").hexdigest()


def read_blob(layout: Path, descriptor: dict) -> Path:
    digest = descriptor["digest"]
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", digest) is not None, "Invalid OCI digest")
    path = layout / "blobs" / "sha256" / digest.split(":")[1]
    require(path.is_file() and path.stat().st_size == descriptor["size"] and file_hash(path) == digest,
            f"OCI blob failed integrity verification: {digest}")
    return path


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")


def candidate(layout: Path, arch: str, revision: str) -> tuple[dict, dict]:
    index = read_json(layout / "index.json")
    children = index["manifests"]
    require(len(children) == 1 and children[0]["mediaType"] == MANIFEST, "Expected one OCI image manifest")
    descriptor = children[0]
    require(descriptor["platform"]["os"] == "linux" and descriptor["platform"]["architecture"] == arch,
            "Unexpected OCI platform")
    manifest = read_json(read_blob(layout, descriptor))
    config = read_json(read_blob(layout, manifest["config"]))
    require(config["os"] == "linux" and config["architecture"] == arch, "Unexpected image config platform")
    require(config["config"]["Labels"][REVISION_LABEL] == revision, "Image revision does not match source")
    require(config["config"]["User"] == "568:568", "Unexpected image user")
    for layer in manifest["layers"]:
        read_blob(layout, layer)
    return descriptor, manifest


def validate_scan(scan: dict, config_digest: str, *, require_native: bool = False) -> None:
    require(scan["Metadata"]["ImageID"] == config_digest, "Scan covered another image")
    results = scan["Results"]
    require(any(row.get("Class") == "os-pkgs" and row.get("Type") == "ubuntu" for row in results),
            "Missing Ubuntu scan result")
    require(any(row.get("Class") == "lang-pkgs" and row.get("Type") == "python-pkg" for row in results),
            "Missing installed Python package scan result")
    for row in results:
        for finding in row.get("Vulnerabilities", []) + row.get("Secrets", []):
            require(finding["Severity"] not in {"HIGH", "CRITICAL"}, "HIGH/CRITICAL scanner finding")

    native = scan.get("NativeComponents")
    if require_native or native is not None:
        require(isinstance(native, dict) and isinstance(native.get("matches"), list)
                and native.get("descriptor", {}).get("db", {}).get("status", {}).get("valid") is True, "Missing independent native component scan")
        for finding in native["matches"]:
            require(finding["vulnerability"]["severity"].lower() not in {"high", "critical"},
                    f"HIGH/CRITICAL native finding: {finding['vulnerability']['id']}")


def validate_native_evidence(bundle: Path, arch: str, revision: str, image_digest: str, config_digest: str) -> None:
    inventory = read_json(bundle / "native-inventory.json")
    require(inventory["revision"] == revision and inventory["manifest"] == image_digest
            and inventory["config"] == config_digest
            and inventory["machine"] == {"amd64": "x86_64", "arm64": "aarch64"}[arch],
            "Native inventory is from another image")
    regression = (bundle / "regression.txt").read_text().splitlines()
    required = ("native-inventory.json", "office-inventory.json", "ffmpeg-runtime.json",
                "native-components.cdx.json", "python-audit.json", "python-audit-osv.json")
    for name in required:
        digest = file_hash(bundle / name).removeprefix("sha256:")
        require(f"{digest}  evidence/{name}" in regression, f"Unbound qualification report: {name}")


def certify(bundle: Path, layout: Path, arch: str, revision: str, *, require_native: bool = False) -> None:
    descriptor, manifest = candidate(layout, arch, revision)
    validate_scan(read_json(bundle / "scan.json"), manifest["config"]["digest"], require_native=require_native)
    if require_native:
        validate_native_evidence(bundle, arch, revision, descriptor["digest"], manifest["config"]["digest"])

    sbom = read_json(bundle / "sbom.cdx.json")
    require(sbom["bomFormat"] == "CycloneDX" and bool(sbom["components"]), "Missing image SBOM contents")
    require(bool(read_json(bundle / "trivy-db.json")["VulnerabilityDB"]["UpdatedAt"]),
            "Missing scanner database metadata")
    record = {
        "revision": revision,
        "platform": f"linux/{arch}",
        "image_digest": descriptor["digest"],
        "config_digest": manifest["config"]["digest"],
        "evidence": {name: file_hash(bundle / name) for name in (
            "candidate.oci.tar", "scan.json", "sbom.cdx.json", "trivy-db.json", "regression.txt"
        )},
    }
    write_json(bundle / "qualification.json", record)
    print(f"Verified linux/{arch} {descriptor['digest']} from {revision}")


def assemble(root: Path, destination: Path, revision: str, reports: Path | None = None, *, require_native: bool = False) -> None:
    require(not require_native or reports is not None, "Separate native qualification reports are required")
    destination.mkdir()
    blobs = destination / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    descriptors = []
    for arch in ARCHES:
        bundle = root / f"candidate-{arch}"
        record = read_json(bundle / "qualification.json")
        require(record["revision"] == revision and record["platform"] == f"linux/{arch}",
                "Qualification record has a different source or platform")
        expected_files = {"candidate.oci.tar", "scan.json", "sbom.cdx.json", "trivy-db.json", "regression.txt"}
        require(set(record["evidence"]) == expected_files, "Qualification evidence is incomplete")
        for name, digest in record["evidence"].items():
            require(file_hash(bundle / name) == digest, f"Artifact fingerprint changed: {name}")
        if reports is not None:
            report = reports / f"qualification-{arch}"
            for name in (expected_files - {"candidate.oci.tar"}) | {"qualification.json"}:
                require(file_hash(bundle / name) == file_hash(report / name),
                        f"Image bundle differs from the separately retained report: {arch}/{name}")
            if require_native:
                validate_native_evidence(report, arch, revision, record["image_digest"], record["config_digest"])
        layout = root / f"layout-{arch}"
        with tarfile.open(bundle / "candidate.oci.tar") as archive:
            archive.extractall(layout, filter="data")
        descriptor, manifest = candidate(layout, arch, revision)
        require(descriptor["digest"] == record["image_digest"] and
                manifest["config"]["digest"] == record["config_digest"], "Unqualified OCI artifact")
        validate_scan(read_json(bundle / "scan.json"), record["config_digest"], require_native=require_native)
        for entry in (descriptor, manifest["config"], *manifest["layers"]):
            source = read_blob(layout, entry)
            target = blobs / source.name
            if not target.exists():
                shutil.copyfile(source, target)
        descriptors.append({key: descriptor[key] for key in ("mediaType", "digest", "size", "platform")})
        shutil.rmtree(layout)

    index = {"schemaVersion": 2, "mediaType": INDEX, "manifests": descriptors}
    index_blob = blobs / "new-index"
    write_json(index_blob, index)
    digest = file_hash(index_blob)
    size = index_blob.stat().st_size
    index_blob.rename(blobs / digest.split(":")[1])
    write_json(destination / "oci-layout", {"imageLayoutVersion": "1.0.0"})
    write_json(destination / "index.json", {
        "schemaVersion": 2,
        "manifests": [{"mediaType": INDEX, "digest": digest, "size": size,
                       "annotations": {"org.opencontainers.image.ref.name": "release"}}],
    })
    print(digest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("certify", "assemble"):
        cmd = commands.add_parser(command)
        cmd.add_argument("bundle", type=Path)
        cmd.add_argument("layout", type=Path)
        cmd.add_argument("revision")
        cmd.add_argument("--require-native", action="store_true")
        if command == "certify":
            cmd.add_argument("arch", choices=ARCHES)
        else:
            cmd.add_argument("--reports", type=Path)
    args = parser.parse_args()
    require(re.fullmatch(r"[a-f0-9]{40}", args.revision) is not None, "Invalid source revision")
    if args.command == "certify":
        certify(args.bundle, args.layout, args.arch, args.revision, require_native=args.require_native)
    else:
        assemble(args.bundle, args.layout, args.revision, args.reports, require_native=args.require_native)


if __name__ == "__main__":
    main()
