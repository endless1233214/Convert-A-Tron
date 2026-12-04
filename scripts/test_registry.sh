#!/usr/bin/env bash
set -euo pipefail
layout=$1
revision=$2
architecture=$3
registry=convert-a-tron-disposable-registry
app=convert-a-tron-digest-smoke

cleanup() {
    docker rm -fv "$app" "$registry" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run --detach --name "$registry" --publish 127.0.0.1::5000 \
    registry:3@sha256:29172d09b5bc18e830ee72cb587f969766f6305b479daacab52575e1bbc2746917
address=$(docker port "$registry" 5000/tcp)
for attempt in $(seq 1 30); do
    if curl --fail --silent --max-time 2 "http://$address/v2/" >/dev/null; then break; fi
    test "$attempt" -lt 30
    sleep 1
done

destination="$address/convert-a-tron"
python -m scripts.rehearse_registry "$layout" "$destination" "$registry" "$revision" v0.0.2
index_digest=$(jq -er '.manifests[0].digest' "$layout/index.json")
manifest=$(jq -er --arg arch "$architecture" '.manifests[] | select(.platform.architecture == $arch) | .digest' \
    "$layout/blobs/sha256/${index_digest#sha256:}")

docker pull --platform "linux/$architecture" "$destination@$index_digest"
docker pull --platform "linux/$architecture" "$destination@$manifest"
test "$(docker image inspect --format '{{.Descriptor.Digest}}' "$destination@$manifest")" = "$manifest"
docker run --detach --pull never --platform "linux/$architecture" --name "$app" \
    --network none --read-only --cap-drop ALL --security-opt no-new-privileges=true \
    --pids-limit 256 --memory 4g --tmpfs /tmp:size=64m,mode=1777 \
    --tmpfs /data:size=32m,mode=0700,uid=568,gid=568 "$destination@$manifest"
test "$(docker inspect --format '{{.ImageManifestDescriptor.Digest}}' "$app")" = "$manifest"
for attempt in $(seq 1 45); do
    if docker exec "$app" python -c 'import json, os, urllib.request; assert os.getuid() == os.getgid() == 568; assert json.load(urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=2))["status"] == "ok"' 2>/dev/null; then
        echo "PASS native linux/$architecture started from immutable registry manifest $manifest"
        break
    fi
    if [ "$attempt" -eq 45 ]; then docker logs "$app"; exit 1; fi
    sleep 1
done

if [ "$architecture" = amd64 ]; then
    bash scripts/test_truenas_catalog.sh "$destination" "$index_digest"
fi
