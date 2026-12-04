#!/bin/sh
set -eu
candidate=$1
# Platform manifests in the previous public release's OCI index.
case "$2" in
    amd64) previous=8fef80c654f8bed11b100f1b2dc0fa5d377c16a6fa1df17f12e1e85659911560 ;;
    arm64) previous=ffb6e92e06baa4ee0b18a61038c8a3fc243be57faef23adfbee9e34ea9f11eb4 ;;
    *) echo "Unsupported rollback test platform" >&2; exit 2 ;;
esac
baseline="ghcr.io/endless1233214/convert-a-tron@sha256:$previous"
selected=$baseline

compose() {
    CONVERT_A_TRON_IMAGE="$selected" docker compose --project-name cat-rollback-qualification \
        --file compose.dockge.yml --file tests/compose.rollback.yml "$@"
}

cleanup() {
    compose down --volumes >/dev/null 2>&1 || true
}
trap cleanup EXIT

switch_to() {
    selected=$1
    compose up --detach --no-build --pull never
    container=$(compose ps --quiet convert-a-tron)
    digest=$(docker image inspect --format '{{.Descriptor.Digest}}' "$selected")
    test "$(docker inspect --format '{{.ImageManifestDescriptor.Digest}}' "$container")" = "$digest"
    test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$container")" = none
    test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$container")" = true
    for attempt in $(seq 1 45); do
        if compose exec -T convert-a-tron python -c '
import json
import urllib.request
with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=2) as result:
    assert json.load(result)["status"] == "ok"
' 2>/dev/null; then
            echo "Healthy with $selected"
            return
        fi
        if [ "$attempt" -eq 45 ]; then
            compose logs --tail 15
            return 1
        fi
        sleep 1
    done
}

check_volume() {
    compose exec -T convert-a-tron python -c '
from pathlib import Path
assert Path("/data/rollback-qualification").read_text() == "disposable volume marker"
'
}

docker pull "$baseline"
switch_to "$baseline"
compose exec -T convert-a-tron python -c '
from pathlib import Path
Path("/data/rollback-qualification").write_text("disposable volume marker")
'
switch_to "$candidate"
check_volume
switch_to "$baseline"
check_volume
echo "PASS disposable Compose rollout and rollback by image identity with a retained test volume"
