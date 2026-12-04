#!/bin/sh
set -eu
image=$1
normal=convert-a-tron-resource-normal
small=convert-a-tron-resource-small

cleanup() {
    docker rm -fv "$normal" "$small" >/dev/null 2>&1 || true
}
trap cleanup EXIT

start() {
    docker run --detach --pull never --name "$1" --publish 127.0.0.1::8080 \
        --read-only --cap-drop ALL --security-opt no-new-privileges=true --memory 4g --pids-limit 256 \
        --tmpfs /tmp:size=128m,mode=1777 --tmpfs "/data:size=$2,mode=0700,uid=568,gid=568" \
        --env MAX_CONCURRENT_JOBS=2 --env MAX_UPLOAD_MB=32 --env MAX_REQUEST_MB=36 \
        --env MAX_OUTPUT_MB=16 --env STAGED_UPLOAD_TTL_SECONDS=2 "$image" >/dev/null
}

start "$normal" 192m
start "$small" 8m
python -m scripts.measure_candidate "$normal" "$small"
