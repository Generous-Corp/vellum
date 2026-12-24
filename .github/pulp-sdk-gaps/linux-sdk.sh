#!/bin/bash
# Builds and installs the SDK the way the release profile does.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_PROFILE=release > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
grep -iE "jack|x11|gpu" ../configure.log | head
cmake --build build --parallel 4 --target pulp-sdk-install-dependencies -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
cmake --install build --prefix "$RUNNER_TEMP/sdk" > ../install.log 2>&1 || { tail -40 ../install.log; exit 1; }
tar czf "$RUNNER_TEMP/pulp-sdk-fixed.tar.gz" -C "$RUNNER_TEMP" sdk; ls -l "$RUNNER_TEMP/pulp-sdk-fixed.tar.gz"
echo "=== the documented packages"; tools/ci/documented_packages_smoke.sh "$RUNNER_TEMP/sdk" 2>&1 | tail -30
