from __future__ import annotations

import json
import tarfile

import pytest

from scripts import oci_release

REVISION = "1" * 40


def blob(layout, value, media_type):
    pending = layout / "blob"
    oci_release.write_json(pending, value)
    digest = oci_release.file_hash(pending)
    size = pending.stat().st_size
    pending.rename(layout / "blobs" / "sha256" / digest.removeprefix("sha256:"))
    return {"digest": digest, "size": size, "mediaType": media_type}


def bundle(tmp_path, arch):
    layout = tmp_path / f"build-{arch}"
    (layout / "blobs" / "sha256").mkdir(parents=True)
    config = blob(layout, {
        "os": "linux",
        "architecture": arch,
        "config": {"User": "568:568", "Labels": {oci_release.REVISION_LABEL: REVISION}},
    }, "application/vnd.oci.image.config.v1+json")
    manifest = blob(layout, {"schemaVersion": 2, "config": config, "layers": []}, oci_release.MANIFEST)
    manifest["platform"] = {"os": "linux", "architecture": arch}
    oci_release.write_json(layout / "index.json", {"schemaVersion": 2, "manifests": [manifest]})
    oci_release.write_json(layout / "oci-layout", {"imageLayoutVersion": "1.0.0"})

    evidence = tmp_path / f"candidate-{arch}"
    evidence.mkdir()
    with tarfile.open(evidence / "candidate.oci.tar", "w") as archive:
        archive.add(layout, arcname=".")
    scan = {
        "Metadata": {"ImageID": config["digest"]},
        "Results": [{"Class": "os-pkgs", "Type": "ubuntu"},
                    {"Class": "lang-pkgs", "Type": "python-pkg"}],
    }
    oci_release.write_json(evidence / "scan.json", scan)
    oci_release.write_json(evidence / "sbom.cdx.json", {"bomFormat": "CycloneDX", "components": [{"name": "test-pkg"}]})
    oci_release.write_json(evidence / "trivy-db.json", {"VulnerabilityDB": {"UpdatedAt": "test-date"}})
    (evidence / "regression.txt").write_text("fixture: tests passed")
    return evidence, layout, manifest, scan


def test_released_index_keeps_both_manifest_digests(tmp_path):
    expected = []
    for arch in oci_release.ARCHES:
        evidence, layout, descriptor, _ = bundle(tmp_path, arch)
        expected.append(descriptor["digest"])
        oci_release.certify(evidence, layout, arch, REVISION)
    target = tmp_path / "release"
    oci_release.assemble(tmp_path, target, REVISION)
    root = json.loads((target / "index.json").read_text())
    index = oci_release.read_json(oci_release.read_blob(target, root["manifests"][0]))
    assert [manifest["digest"] for manifest in index["manifests"]] == expected


def test_missing_high_unfixed_or_mismatched_scan_fails_closed(tmp_path):
    evidence, layout, _, scan = bundle(tmp_path, "amd64")
    scan["Results"][0]["Vulnerabilities"] = [{"Severity": "HIGH", "FixedVersion": ""}]
    oci_release.write_json(evidence / "scan.json", scan)
    with pytest.raises(ValueError, match="HIGH/CRITICAL"):
        oci_release.certify(evidence, layout, "amd64", REVISION)
    scan["Results"].pop(0)
    oci_release.write_json(evidence / "scan.json", scan)
    with pytest.raises(ValueError, match="Missing Ubuntu"):
        oci_release.certify(evidence, layout, "amd64", REVISION)
    scan["Metadata"]["ImageID"] = "sha256:wrong"
    oci_release.write_json(evidence / "scan.json", scan)
    with pytest.raises(ValueError, match="another image"):
        oci_release.certify(evidence, layout, "amd64", REVISION)
    assert not (evidence / "qualification.json").exists()


def test_changed_artifact_is_rejected(tmp_path):
    evidence, layout, _, _ = bundle(tmp_path, "amd64")
    oci_release.certify(evidence, layout, "amd64", REVISION)
    (evidence / "regression.txt").write_text("changed after qualification")
    with pytest.raises(ValueError, match="Artifact fingerprint changed"):
        oci_release.assemble(tmp_path, tmp_path / "release", REVISION)


def test_separately_retained_report_must_match_candidate(tmp_path):
    import shutil

    evidence, layout, _, _ = bundle(tmp_path, "amd64")
    oci_release.certify(evidence, layout, "amd64", REVISION)
    reports = tmp_path / "reports"
    independent = reports / "qualification-amd64"
    shutil.copytree(evidence, independent, ignore=shutil.ignore_patterns("*.tar"))
    tampered = evidence / "regression.txt"
    tampered.write_text("replaced after the report was uploaded")
    oci_release.certify(evidence, layout, "amd64", REVISION)
    with pytest.raises(ValueError, match="separately retained report"):
        oci_release.assemble(tmp_path, tmp_path / "release", REVISION, reports)


def test_independent_native_scan_preserves_the_release_gate(tmp_path):
    evidence, layout, _, scan = bundle(tmp_path, "amd64")
    with pytest.raises(ValueError, match="Missing independent native component scan"):
        oci_release.certify(evidence, layout, "amd64", REVISION, require_native=True)
    scan["NativeComponents"] = {
        "descriptor": {"db": {"status": {"valid": True}}},
        "matches": [{"vulnerability": {"id": "CVE-TEST", "severity": "Critical"}}],
    }
    oci_release.write_json(evidence / "scan.json", scan)
    with pytest.raises(ValueError, match="HIGH/CRITICAL native finding"):
        oci_release.certify(evidence, layout, "amd64", REVISION, require_native=True)
    assert not (evidence / "qualification.json").exists()
