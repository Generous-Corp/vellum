#!/bin/bash
# Throwaway: public Pulp main plus the Linux release recipe, built against the released Vellum v0.2.14 SDK.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); platform=$1
export CARGO_TERM_COLOR=never
cd "$RUNNER_TEMP"
git clone -q --filter=blob:none https://github.com/Generous-Corp/pulp pulp
cd pulp
git checkout -q fba709fa6308924fc58069adaea73775d733974a
git apply --index "$here/recipe.patch"
# This trial measures the floor itself, so the recipe's own ceiling must not stop it first.
sed -i 's/62: (2, 35)/62: (2, 39)/' tools/scripts/check_linux_sdk_elf.py; grep -q '62: (2, 39)' tools/scripts/check_linux_sdk_elf.py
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
