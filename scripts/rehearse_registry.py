"""Verify interrupted, idempotent, and conflicting transfers on a disposable registry."""
from __future__ import annotations

import argparse
import subprocess
import time
from pathlib import Path

from scripts.oci_release import require
from scripts.transfer_oci import Registry, raw_digest, transfer, validate_destination, verify_layout


def interrupt_during_upload(layout: Path, registry: Registry, container: str, version: str) -> None:
    require(registry.read_manifest(f":{version}") is None, "Expected an empty rehearsal registry")
    with subprocess.Popen(registry.copy_command(layout, version), stdout=subprocess.DEVNULL) as process:
        try:
            for _ in range(200):
                logs = subprocess.check_output(["docker", "logs", container], stderr=subprocess.STDOUT)
                if b"/blobs/uploads/" in logs and b"POST" in logs and process.poll() is None:
                    process.terminate()
                    ret = process.wait(timeout=15)
                    require(ret != 0, "Upload completed before interruption")
                    require(registry.read_manifest(f":{version}") is None, "Interrupted upload exposed a tag")
                    print("Interrupted transfer after the registry accepted a blob upload session", flush=True)
                    return
                if process.poll() is not None:
                    break
                time.sleep(0.15)
            raise RuntimeError("Could not observe an in-flight registry upload")
        finally:
            if process.poll() is None:
                process.kill()


def rehearse(layout: Path, registry: Registry, container: str, revision: str, version: str) -> None:
    interrupt_during_upload(layout, registry, container, version)
    index, children = transfer(layout, registry, revision, version)
    require(transfer(layout, registry, revision, version)[0] == index, "Identical retry changed the index")
    require(registry.read_manifest(":latest") is None, "Rehearsal wrote latest")
    print("Interrupted transfer recovered. Identical retry is idempotent.", flush=True)

    # Use a real platform manifest as a different, already-used version tag.
    conflict_tag = "v0.0.1"
    platform_digest = children[0]["digest"]
    subprocess.run(["skopeo", "copy", "--preserve-digests", "--src-tls-verify=false", "--dest-tls-verify=false",
                    f"docker://{registry.image}@{platform_digest}", f"docker://{registry.image}:{conflict_tag}"], check=True)
    try:
        transfer(layout, registry, revision, conflict_tag)
    except ValueError as exc:
        require("already names a different digest" in str(exc), "Unexpected conflict failure")
    else:
        raise RuntimeError("Transfer overwrote an existing version")
    require(raw_digest(registry.require_manifest(f":{conflict_tag}", platform_digest)) == platform_digest,
            "Conflicting tag changed")
    require(registry.require_manifest(f":sha-{revision}", index) is not None, "Commit-specific tag changed")
    print("Conflicting version was rejected without overwriting")

    # The second repository is isolated from the successfully qualified tags above.
    shadow = Registry(registry.image + "-conflict", rehearsal=True)
    sha_tag = f"sha-{revision}"
    subprocess.run(["skopeo", "copy", "--preserve-digests", "--src-tls-verify=false", "--dest-tls-verify=false",
                    f"docker://{registry.image}@{platform_digest}", f"docker://{shadow.image}:{sha_tag}"], check=True)
    try:
        transfer(layout, shadow, revision, version)
    except ValueError as exc:
        require(f"Immutable tag {sha_tag} already names a different digest" in str(exc), "Unexpected conflict failure")
    else:
        raise RuntimeError("Transfer overwrote an existing commit tag")
    shadow.require_manifest(f":{sha_tag}", platform_digest)
    require(shadow.read_manifest(f":{version}") is None, "Version published despite a conflicting commit tag")
    print("Conflicting commit tag was rejected before writing the version")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layout", type=Path)
    parser.add_argument("image")
    parser.add_argument("container")
    parser.add_argument("revision")
    parser.add_argument("version")
    args = parser.parse_args()
    validate_destination(args.image, True, args.revision, update_latest=False)
    verify_layout(args.layout, args.revision)
    rehearse(args.layout, Registry(args.image, rehearsal=True), args.container, args.revision, args.version)


if __name__ == "__main__":
    main()
