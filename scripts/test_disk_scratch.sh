#!/usr/bin/env bash
# Disposable Linux runner only. Privilege is needed to provision the host test
# filesystem; the application container remains unprivileged.
set -euo pipefail
image=$1
scenario=${2:-smoke}
duration=${3:-0}
scratch=$(mktemp -d "${RUNNER_TEMP:-/tmp}/cat-scratch.XXXXXX")
container=cat-scratch-qualification
directory="$scratch/mount"
mounted=false
started=false

cleanup() {
    if "$started"; then docker rm -fv "$container" >/dev/null 2>&1 || true; fi
    if "$mounted"; then sudo umount "$directory" || return; fi
    rm -f "$scratch/test.ext4"
    rmdir "$directory" "$scratch"
}
trap cleanup EXIT
mkdir "$directory"
if [ "$scenario" = large ]; then
    if [ "$(df -Pk "$scratch" | awk 'END{print $4}')" -lt 8388608 ]; then
        printf '{"mode":"large","skipped":"runner has less than 8 GiB free"}\n'
        exit 0
    fi
    size=3584
    budget=2800
    upload=2200
    request=2230
else
    size=384
    budget=224
    upload=40
    request=44
fi
fallocate -l "${size}M" "$scratch/test.ext4"
mkfs.ext4 -q -F -m 0 "$scratch/test.ext4"
sudo mount -o loop,nosuid,nodev,noexec "$scratch/test.ext4" "$directory"
mounted=true
sudo chown 568:568 "$directory"
sudo chmod 0700 "$directory"
docker run --detach --pull never --name "$container" --publish 127.0.0.1::8080 \
    --read-only --cap-drop ALL --security-opt no-new-privileges=true --memory 4g --pids-limit 256 \
    --tmpfs /tmp:size=32m,mode=1777 --mount "type=bind,src=$directory,dst=/data" \
    --env SCRATCH_MODE=disk --env "DISK_MOUNT_LIMIT_MB=$size" --env "DISK_BUDGET_MB=$budget" \
    --env "MAX_UPLOAD_MB=$upload" --env "MAX_REQUEST_MB=$request" \
    --env MAX_OUTPUT_MB=24 --env WORKSPACE_MARGIN_MB=16 --env MAX_CONCURRENT_JOBS=2 \
    --env MAX_STAGED_UPLOADS=2 --env STAGED_UPLOAD_TTL_SECONDS=10 "$image" >/dev/null
started=true
python -m scripts.qualify_scratch "$container" "$scenario" "$duration"
