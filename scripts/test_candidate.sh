#!/bin/sh
set -eu
image=$1
name=convert-a-tron-qualification
volume=convert-a-tron-qualification-jobs

cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT
test "$(docker image inspect --format '{{.Config.User}}' "$image")" = "568:568"
docker run -d --name "$name" --pull never --publish 127.0.0.1::8080 \
    --read-only --cap-drop ALL --security-opt no-new-privileges=true \
    --tmpfs /tmp:size=1G,mode=1777 --memory 4g --pids-limit 256 \
    --env MAX_CONCURRENT_JOBS=2 --env MAX_REQUEST_MB=8 --env MAX_UPLOAD_MB=2 \
    --mount "type=volume,src=$volume,dst=/data" "$image"
address=$(docker port "$name" 8080/tcp)
for attempt in $(seq 1 90); do
    if curl --fail --silent --max-time 2 "http://$address/health"; then
        break
    fi
    if [ "$attempt" -eq 90 ]; then
        docker logs --tail 20 "$name"
        exit 1
    fi
    sleep 1
done

docker exec "$name" python -c '
import os
from pathlib import Path
assert os.getuid() == os.getgid() == 568
assert not Path("/usr/bin/pebble").exists()
status = Path("/proc/self/status").read_text()
assert "CapEff:\t0000000000000000" in status and "NoNewPrivs:\t1" in status
assert "ro" in next(x.split()[5].split(",") for x in Path("/proc/self/mountinfo").read_text().splitlines() if x.split()[4] == "/")
'
for attempt in $(seq 1 45); do
    if [ "$(docker inspect --format '{{.State.Health.Status}}' "$name")" = healthy ]; then
        break
    fi
    if [ "$attempt" -eq 45 ]; then
        docker inspect --format '{{json .State.Health}}' "$name"
        exit 1
    fi
    sleep 1
done

set --
if [ -n "${IMAGE_LEGACY_JUNIT:-}" ]; then
    set -- "--junitxml=$IMAGE_LEGACY_JUNIT"
fi

if ! CONVERTATRON_SMOKE_URL="http://$address" CONVERTATRON_SMOKE_CONTAINER="$name" \
    python -m pytest -q tests/test_candidate.py tests/test_image_candidate.py "$@"; then
    docker logs --tail 60 "$name" >&2
    exit 1
fi
