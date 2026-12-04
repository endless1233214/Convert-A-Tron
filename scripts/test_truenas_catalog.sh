#!/usr/bin/env bash
set -euo pipefail
repository=$1
index_digest=$2
catalog_revision=bc2737dfe9b0ea3e7b88af58f1e0e836c2e8ebac
renderer=ghcr.io/truenas/apps_validation:slim@sha256:7e572762185554700b1357250ff2dca995695ac556cc9a82ffbedeb976223c2626
workspace=$(mktemp -d)
project=cat-truenas-catalog-qualification
app=ix-dev/community/convert-a-tron
source_dir=$(pwd)/packaging/truenas/$app
rendered="$workspace/apps/$app/templates/rendered/docker-compose.yaml"
compose() { docker compose --project-name "$project" --file "$rendered" "$@"; }

cleanup() {
    if test -f "$rendered"; then compose down >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

git init --quiet "$workspace/apps"
git -C "$workspace/apps" remote add origin https://github.com/truenas/apps.git
git -C "$workspace/apps" sparse-checkout set .github/scripts library
git -C "$workspace/apps" fetch --quiet --depth 1 --filter=blob:none origin "$catalog_revision"
git -C "$workspace/apps" checkout --quiet --detach FETCH_HEAD
mkdir -p "$workspace/apps/${app%/*}"
cp -R "$source_dir" "$workspace/apps/$app"

# Only the disposable checkout points to the loopback registry.
cat_test_repo="$repository" cat_test_digest="$index_digest" python - "$workspace/apps/$app/ix_values.yaml" <<'PY'
import os, sys
from pathlib import Path
import yaml
path = Path(sys.argv[1])
values = yaml.safe_load(path.read_text())
values["images"]["image"] = {
    "repository": os.environ["cat_test_repo"],
    "tag": "v0.0.2@" + os.environ["cat_test_digest"],
}
path.write_text(yaml.safe_dump(values), encoding="utf-8")
PY

(cd "$workspace/apps" && python - "$app" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, ".github/scripts")
from common import read_yaml
from generate_metadata import build_item
from prepare_libs import prepare_app_libs
app = Path(sys.argv[1])
metadata = read_yaml(app / "app.yaml")
assert build_item(metadata) == read_yaml(app / "item.yaml")
assert read_yaml(Path("library/hashes.yaml"))[metadata["lib_version"]] == metadata["lib_version_hash"]
prepare_app_libs(app)
PY
)

for variant in basic-values two-workers-values; do
    docker run --rm --platform linux/amd64 --network none --user "$(id -u):$(id -g)" \
        --mount "type=bind,source=$workspace/apps,target=/workspace" --env FAKE_ENV=1 \
        --entrypoint apps_render_app "$renderer" render --path="/workspace/$app" \
        --values="/workspace/$app/templates/test_values/$variant.yaml"
    compose config --quiet
    port=38086
    expected_jobs=1
    if [ "$variant" = two-workers-values ]; then port=38087; expected_jobs=2; fi
    python - "$rendered" "$repository:v0.0.2@$index_digest" "$port" \
        "$workspace/apps/$app/templates/test_values/$variant.yaml" <<'PY'
import sys
from pathlib import Path
import yaml
data = yaml.safe_load(Path(sys.argv[1]).read_text())
values = yaml.safe_load(Path(sys.argv[4]).read_text())
cfg = values["conversion"]
assert list(data["services"]) == ["convert-a-tron"]
app = data["services"]["convert-a-tron"]
assert app["image"] == sys.argv[2]
assert app["user"] == "568:568" and app["read_only"] is True
assert "ALL" in app["cap_drop"] and not app.get("cap_add")
assert any(setting.startswith("no-new-privileges") for setting in app["security_opt"])
assert not app.get("privileged") and app.get("network_mode") != "host"
assert not app.get("volumes") and not app.get("devices")
assert any(mount.startswith("/tmp:") and "uid=568" in mount and f"size={cfg['spool_mib'] * 2**20}" in mount for mount in app["tmpfs"])
assert any(mount.startswith("/data:") and "uid=568" in mount and f"size={cfg['jobs_mib'] * 2**20}" in mount for mount in app["tmpfs"])
limits = app["deploy"]["resources"]["limits"]
assert limits["pids"] == 256
assert float(limits["cpus"]) == values["resources"]["limits"]["cpus"]
assert limits["memory"] == f"{values['resources']['limits']['memory']}M"
for variable, setting in {"MAX_UPLOAD_MB": "upload_mib", "MAX_REQUEST_MB": "request_mib",
                          "MAX_OUTPUT_MB": "output_mib", "MAX_CONCURRENT_JOBS": "jobs",
                          "CONVERSION_TIMEOUT_SECONDS": "timeout_seconds", "JOB_TTL_MINUTES": "retention_minutes"}.items():
    assert int(app["environment"][variable]) == cfg[setting]
assert data["x-portals"][0]["port"] == int(sys.argv[3])
PY
    compose up --detach --wait --wait-timeout 60
    curl --fail --silent "http://127.0.0.1:$port/health" | jq -e '.status == "ok"'
    curl --fail --silent "http://127.0.0.1:$port/api/capabilities" | \
        jq -e --argjson jobs "$expected_jobs" '.max_concurrent_jobs == $jobs'
    compose exec -T convert-a-tron python -c 'import sys; from PIL import Image; Image.new("RGB",(16,16),"green").save(sys.stdout.buffer,format="PNG")' > "$workspace/input.png"
    curl --fail --silent --output "$workspace/result.jpg" --form "file=@$workspace/input.png" \
        --form output_format=jpg "http://127.0.0.1:$port/api/convert"
    compose exec -T convert-a-tron python -c 'import sys; from PIL import Image; import io; im=Image.open(io.BytesIO(sys.stdin.buffer.read())); assert im.format=="JPEG" and im.size==(16,16); im.load()' < "$workspace/result.jpg"
    compose down
    echo "PASS TrueNAS official renderer, hardened Compose, portal and conversion with $variant"
done
