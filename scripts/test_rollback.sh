#!/bin/sh
set -eu
candidate=$1
case "$2" in
    amd64|arm64) arch=$2 ;;
    *) echo "Unsupported rollback test platform" >&2; exit 2 ;;
esac
test "$(docker image inspect --format '{{.Architecture}}' "$candidate")" = "$arch"
baseline="convert-a-tron:rollback-fixture-$arch"
selected=$baseline
stopped=

compose() {
    CONVERT_A_TRON_IMAGE="$selected" docker compose --project-name cat-rollback-qualification \
        --file compose.dockge.yml --file tests/compose.rollback.yml "$@"
}

cleanup() {
    compose down --volumes >/dev/null 2>&1 || true
    if [ -n "$stopped" ]; then
        docker rm "$stopped" >/dev/null 2>&1 || true
    fi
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

# Create a distinct local manifest with the same qualified runtime. This exercises
# Compose rollback and volume retention without starting an affected public build.
stopped=$(docker create --network none "$candidate")
docker commit --change 'LABEL org.opencontainers.image.title="Convert-A-Tron rollback fixture"' "$stopped" "$baseline" > /dev/null
fixture_digest=$(docker image inspect --format '{{.Descriptor.Digest}}' "$baseline")
candidate_digest=$(docker image inspect --format '{{.Descriptor.Digest}}' "$candidate")
test -n "$fixture_digest"
test "$fixture_digest" != "$candidate_digest"
switch_to "$baseline"
compose exec -T convert-a-tron python -c '
from pathlib import Path
Path("/data/rollback-qualification").write_text("disposable volume marker")
'
switch_to "$candidate"
check_volume
switch_to "$baseline"
check_volume
echo "PASS disposable Compose rollout and rollback by local manifest identity with a retained test volume"
