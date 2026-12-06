#!/usr/bin/env bash
# Provision disposable filesystems only. The application container has no privileges.
set -euo pipefail
image=$1
mode=${2:-disk}
source_mode=${3:-candidate}
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
stage=$(mktemp -d "${RUNNER_TEMP:-/tmp}/cat-queue.XXXXXXXX")
mounted=()
fault_container=''
cleanup() {
    if [[ -n $fault_container ]]; then docker rm -f "$fault_container" >/dev/null 2>&1 || true; fi
    local index
    for ((index=${#mounted[@]}-1; index>=0; index--)); do
        sudo umount "${mounted[index]}" || return
    done
    rm -rf -- "$stage"
}
trap cleanup EXIT

mount_flags=()
provision() {
    local group=$1 name size directory
    mount_flags=()
    for name in control data workspace other; do
        size=96
        if [[ $name == workspace ]]; then size=16; fi
        case "$mode" in
            tmpfs)
                mount_flags+=(--tmpfs "/queue-$name:size=${size}m,nr_inodes=384,uid=568,gid=568,mode=0700")
                ;;
            disk)
                directory="$stage/$group-$name"
                mkdir "$directory"
                truncate -s "${size}M" "$directory.ext4"
                mkfs.ext4 -q -F -m 0 -N 384 "$directory.ext4"
                sudo mount -o loop,nosuid,nodev,noexec "$directory.ext4" "$directory"
                mounted+=("$directory")
                sudo rmdir "$directory/lost+found"
                sudo chown 568:568 "$directory"
                sudo chmod 0700 "$directory"
                mount_flags+=(--mount "type=bind,src=$directory,dst=/queue-$name")
                ;;
            *) return 2 ;;
        esac
    done
}
source_flags=()
if [[ $source_mode == current ]]; then
    source_flags+=(--mount "type=bind,src=$repo/app,dst=/app/app,readonly")
fi
container_flags=(--rm)
run() {
    docker run "${container_flags[@]}" --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges=true \
        --memory 768m --pids-limit 64 --tmpfs /tmp:size=16m,mode=1777 \
        --env "QUEUE_MODE=$mode" --env QUEUE_INITIALIZE=1 --env QUEUE_ORIGIN=https://queue.example.test:9443 \
        --env QUEUE_CONTROL_DIR=/queue-control --env QUEUE_DATA_DIR=/queue-data --env QUEUE_WORKSPACE_DIR=/queue-workspace \
        --env QUEUE_CONTROL_LIMIT_MB=96 --env QUEUE_DATA_LIMIT_MB=96 --env QUEUE_WORKSPACE_LIMIT_MB=16 \
        --env QUEUE_WORKSPACE_INODES=512 --env MAX_UPLOAD_MB=1 --env MAX_REQUEST_MB=2 \
        --mount "type=bind,src=$repo/tests/queue_fixture.py,dst=/app/queue_fixture.py,readonly" \
        "${mount_flags[@]}" "${source_flags[@]}" "$image" python /app/queue_fixture.py "$@"
}
provision primary
run
provision bootstrap
run init-failure
provision migration
run migration
provision migration-v2
run migration-v2
provision background
run background
provision batch
run batch
provision office-batch
run office-batch
provision media-batch
run media-batch
if [[ $mode == disk ]]; then
    for point in probe:execution_claimed probe:attempt_committed conversion_scheduled attempt_before_launch \
                 attempt_launched attempt_reaped output_validated output_copied output_file_synced output_directory_synced \
                 publication_before_commit publication_committed cancellation_committed download_pin_acquired download_pin_released; do
        provision "case-${point//:/-}"
        if [[ $point == attempt_launched ]]; then
            container_flags=(--detach)
            fault_container=$(run execution-crash "$point" external)
            container_flags=(--rm)
            for ((check=0; check<80; check++)); do
                if docker logs "$fault_container" 2>&1 | grep -q 'CRASH READY'; then break; fi
                sleep 0.1
            done
            docker logs "$fault_container" 2>&1 | grep -q 'CRASH READY'
            docker kill "$fault_container" >/dev/null
            test "$(docker wait "$fault_container")" = 137
            docker rm "$fault_container" >/dev/null
            fault_container=''
        elif run execution-crash "$point"; then
            exit 1
        else
            test "$?" -eq 137
        fi
        run execution-recover "$point"
    done
fi
printf 'PASS queue qualification on %s mounts\n' "$mode"
