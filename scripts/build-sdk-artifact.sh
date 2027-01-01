#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 1 ] || { [ "$1" != true ] && [ "$1" != false ]; }; then
  printf 'Usage: %s <single-build: true|false>\n' "${0##*/}" >&2
  exit 2
fi
single_build="$1"
: "${RUNNER_TEMP:?}"
: "${VELLUM_SKIA_ARCHIVE:?}"
: "${VELLUM_MIRROR_DEPS_DIR:?}"
: "${VELLUM_BUILD_JOBS:?}"
if [[ ! "$VELLUM_BUILD_JOBS" =~ ^[1-9][0-9]*$ ]]; then
  echo "VELLUM_BUILD_JOBS must be a positive integer" >&2
  exit 2
fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
first="$RUNNER_TEMP/sdk-first"
second="$RUNNER_TEMP/sdk-second"

node_binary="$(command -v node)"
node_version="$(node -p 'process.versions.node')"
node_platform="$(node -p 'process.platform')"
node_arch="$(node -p 'process.arch')"
node_dist="node-v${node_version}-${node_platform}-${node_arch}.tar.gz"
node_url="https://nodejs.org/dist/v${node_version}/${node_dist}"
sums="$RUNNER_TEMP/node-$node_version.sums"
case "${GITHUB_EVENT_NAME:-}/${GITHUB_REF:-}" in
  push/refs/tags/v*|push/refs/tags/dry-run/v*) test -s "$sums" ;;
  *) curl -o "$sums" -fsSL --retry 8 --retry-delay 15 --retry-all-errors --connect-timeout 20 \
       "https://nodejs.org/dist/v${node_version}/SHASUMS256.txt" ;;
esac
node_dist_sha="$(awk -v name="$node_dist" '$2 == name { print $1 }' "$sums")"
test -n "$node_dist_sha"
node_license="$(node -p "require('path').join(require('path').dirname(require('path').dirname(process.execPath)), 'LICENSE')")"
test -s "$node_license"
NODE_BINARY="$node_binary" NODE_LICENSE="$node_license" NODE_VERSION="$node_version" \
  NODE_URL="$node_url" NODE_DIST_SHA="$node_dist_sha" python3 - <<'PY'
import hashlib, json, os
from pathlib import Path
digest = lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest()
record = {
    "schema": "vellum.node-runtime-provenance.v1",
    "name": "Node.js",
    "version": os.environ["NODE_VERSION"],
    "target": "darwin-arm64",
    "source_url": os.environ["NODE_URL"],
    "distribution_sha256": os.environ["NODE_DIST_SHA"],
    "binary_sha256": digest(os.environ["NODE_BINARY"]),
    "license_file": "LICENSE",
    "license_sha256": digest(os.environ["NODE_LICENSE"]),
}
Path(os.environ["RUNNER_TEMP"], "node-provenance.json").write_text(
    json.dumps(record, indent=2, sort_keys=True) + "\n"
)
PY
build_sdk() {
  local label="$1" output="$2" json="$3" deps="$4" jobs="$5"
  VELLUM_MIRROR_DEPS_DIR="$deps" \
  CMAKE_BUILD_PARALLEL_LEVEL="$jobs" \
  python3 scripts/build_sdk_artifact.py \
    --skia-archive "$VELLUM_SKIA_ARCHIVE" \
    --web-payload "$RUNNER_TEMP/web-payload" \
    --node-binary "$node_binary" \
    --node-license "$node_license" \
    --node-provenance "$RUNNER_TEMP/node-provenance.json" \
    --output-dir "$output" --json 2>&1 > "$json" |
    sed "s/^/[$label] /" >&2
}
# Parallel builds split the job budget and clone the mirror dependencies.
# Release builds run serially to expose timestamps that concurrent builds could share.
if [ "$single_build" = true ]; then
  build_sdk first "$first" "$RUNNER_TEMP/sdk-first.json" \
    "$VELLUM_MIRROR_DEPS_DIR" "$VELLUM_BUILD_JOBS"
elif [ "$VELLUM_BUILD_JOBS" -ge 4 ] && {
  [ "$GITHUB_EVENT_NAME" = pull_request ] ||
  [ "$GITHUB_EVENT_NAME" = merge_group ] ||
  [ "$GITHUB_EVENT_NAME" = workflow_dispatch ]
}; then
  half=$(( VELLUM_BUILD_JOBS / 2 ))
  for side in first second; do
    cp -cRp "$VELLUM_MIRROR_DEPS_DIR" "$RUNNER_TEMP/mirror-deps-$side"
  done
  ( while :; do
      printf '%s free_pages=%s swap=%s\n' "$(date -u +%H:%M:%S)" \
        "$(sysctl -n vm.page_free_count)" "$(sysctl -n vm.swapusage | tr -s ' ')"
      sleep 5
    done ) > "$RUNNER_TEMP/sdk-build-memory.log" 2>&1 &
  sampler_pid=$!
  build_sdk first "$first" "$RUNNER_TEMP/sdk-first.json" \
    "$RUNNER_TEMP/mirror-deps-first" "$half" &
  first_pid=$!
  build_sdk second "$second" "$RUNNER_TEMP/sdk-second.json" \
    "$RUNNER_TEMP/mirror-deps-second" "$half" &
  second_pid=$!
  first_status=0
  second_status=0
  wait "$first_pid" || first_status=$?
  wait "$second_pid" || second_status=$?
  kill "$sampler_pid" 2>/dev/null || true
  page_size="$(sysctl -n hw.pagesize)"
  min_free="$(awk '{sub("free_pages=","",$2); if (min == "" || $2 < min) min = $2} END {print min}' "$RUNNER_TEMP/sdk-build-memory.log")"
  echo "Concurrent SDK builds: minimum free memory $(( ${min_free:-0} * page_size / 1024 / 1024 )) MiB; final $(tail -n 1 "$RUNNER_TEMP/sdk-build-memory.log")"
  if [ "$first_status" -ne 0 ] || [ "$second_status" -ne 0 ]; then
    echo "::error::SDK builds exited $first_status and $second_status"
    exit 1
  fi
else
  build_sdk first "$first" "$RUNNER_TEMP/sdk-first.json" \
    "$VELLUM_MIRROR_DEPS_DIR" "$VELLUM_BUILD_JOBS"
  build_sdk second "$second" "$RUNNER_TEMP/sdk-second.json" \
    "$VELLUM_MIRROR_DEPS_DIR" "$VELLUM_BUILD_JOBS"
fi
