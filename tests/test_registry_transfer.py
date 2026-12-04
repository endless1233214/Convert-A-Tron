from __future__ import annotations

import subprocess

import pytest

from scripts import transfer_oci

REVISION = "a" * 40


def test_approval_is_bound_to_repository_owner_main_and_revision(monkeypatch):
    env = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": transfer_oci.REPOSITORY,
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": REVISION,
        "GITHUB_REPOSITORY_OWNER": "endless1233214",
        "GITHUB_ACTOR": "endless1233214",
        "GITHUB_TRIGGERING_ACTOR": "endless1233214",
        "RELEASE_APPROVED": "true",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    transfer_oci.validate_destination(transfer_oci.PRODUCTION, False, REVISION, update_latest=False)
    monkeypatch.delenv("RELEASE_UPDATE_LATEST", raising=False)
    with pytest.raises(ValueError, match="update latest"):
        transfer_oci.validate_destination(transfer_oci.PRODUCTION, False, REVISION, update_latest=True)
    monkeypatch.setenv("RELEASE_UPDATE_LATEST", "true")
    for key in env:
        with monkeypatch.context() as invalid:
            invalid.setenv(key, "unexpected")
            with pytest.raises(ValueError, match="Explicit owner approval"):
                transfer_oci.validate_destination(transfer_oci.PRODUCTION, False, REVISION, update_latest=False)
    with pytest.raises(ValueError, match="loopback"):
        transfer_oci.validate_destination(transfer_oci.PRODUCTION, True, REVISION, update_latest=False)


@pytest.mark.parametrize("error", [b"reading manifest v1.0.0 in repo: unauthorized: manifest unknown",
                                    b"connection reset", b"tls: unknown certificate"])
def test_registry_lookup_fails_closed_except_missing_manifests(monkeypatch, error):
    command = []

    def fail(args, **kwargs):
        command.extend(args)
        return subprocess.CompletedProcess(args, 1, b"", error)

    monkeypatch.setattr(transfer_oci.subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="Could not verify"):
        transfer_oci.Registry(transfer_oci.PRODUCTION, rehearsal=False).read_manifest(":v1.0.0")
    assert "--tls-verify=true" in command


@pytest.mark.parametrize("detail", ["manifest unknown", "name unknown: repository name not known to registry"])
def test_manifest_absence_recognizes_skopeo_quoted_log(monkeypatch, detail):
    stderr = f'time="2026-12-04T19:54:10Z" level=fatal msg="reading manifest v1.0.0 in repo: {detail}"\n'
    monkeypatch.setattr(transfer_oci.subprocess, "run", lambda args, **kwargs:
                        subprocess.CompletedProcess(args, 1, b"", stderr.encode()))
    assert transfer_oci.Registry(transfer_oci.PRODUCTION, rehearsal=False).read_manifest(":v1.0.0") is None


@pytest.mark.parametrize("conflict", [":v1.0.0", f":sha-{REVISION}"])
def test_immutable_conflict_is_preflighted_before_any_copy(monkeypatch, tmp_path, conflict):
    monkeypatch.setattr(transfer_oci, "verify_layout", lambda *args: ("sha256:expected", []))
    registry = transfer_oci.Registry("127.0.0.1:5000/convert-a-tron", rehearsal=True)
    monkeypatch.setattr(registry, "read_manifest", lambda ref: b"different digest" if ref == conflict else None)

    def unexpected(*args, **kwargs):
        pytest.fail("A collision must prevent all writes")

    monkeypatch.setattr(transfer_oci.subprocess, "run", unexpected)
    with pytest.raises(ValueError, match="already names a different digest"):
        transfer_oci.transfer(tmp_path, registry, REVISION, "v1.0.0")
