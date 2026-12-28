#!/bin/bash
# Throwaway: public Pulp main plus the Linux release recipe, built against the released Vellum v0.2.14 SDK.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); platform=$1
export CARGO_TERM_COLOR=never
cd "$RUNNER_TEMP"
git clone -q --filter=blob:none https://github.com/Generous-Corp/pulp pulp
cd pulp
git checkout -q 3ac58df188118f331cf61261de10b6b03844fcb7
git apply --index "$here/recipe.patch"
# The locally built SDK stands in for the release archive: same name, its own digests.
sdk=$(ls "$RUNNER_TEMP"/a/vellum-sdk-*-linux-x64.tar.gz); export TRIAL_SDK=$sdk
python3 - "$sdk" "$here/pulp.lock" <<'PY'
import json, sys, hashlib, pathlib
sys.path.insert(0, "tools/scripts")
from bundle_vellum_sdk import archive_manifest_digest
sdk = pathlib.Path(sys.argv[1]); lock = pathlib.Path(sys.argv[2]); d = json.loads(lock.read_text())
row = d["vellum"]["sdk"]["linux-x64"]; row["digest"] = hashlib.sha256(sdk.read_bytes()).hexdigest()
row["manifest_digest"] = archive_manifest_digest(sdk, row["digest"]); lock.write_text(json.dumps(d, indent=2) + "\n")
print(row)
PY
sed -i 's|^work="$(cd "$2" .*|&\nmkdir "$work/cache"; cp "$TRIAL_SDK" "$work/cache/vellum-sdk-0.2.14-linux-x64.tar.gz"|' tools/scripts/trial_linux_vellum_sdk.sh
grep -q TRIAL_SDK tools/scripts/trial_linux_vellum_sdk.sh
git -c user.name=trial -c user.email=trial@invalid commit -qam trial
python3 tools/ci/install_linux_build_deps.py --profile native-webview
./setup.sh --ci --deps-only > ../setup.log 2>&1 || { tail -80 ../setup.log; exit 1; }
git status --short | head
export PULP_RELEASE_VELLUM_LOCK="$here/pulp.lock" PULP_BUILD_JOBS="$(nproc)"
rc=0; bash tools/scripts/trial_linux_vellum_sdk.sh "$platform" "$RUNNER_TEMP/trial" > "$RUNNER_TEMP/trial.log" 2>&1 || rc=$?
grep -nE "error:|undefined reference|FAILED|CMake Error|GLIBC|ELF audit|Traceback|\*\*\*" "$RUNNER_TEMP/trial.log" | cut -c1-300 | head -60 || true
tail -60 "$RUNNER_TEMP/trial.log" | cut -c1-300
ls -la "$RUNNER_TEMP/trial" || true
if [ -x "$RUNNER_TEMP/trial/relocated/vellum-consumer" ]; then
  objdump -T "$RUNNER_TEMP/trial/relocated/vellum-consumer" | grep -oE "GLIBC(XX)?_[0-9.]+" | sort -Vu | tail -30
fi
exit $rc
