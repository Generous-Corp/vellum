#!/bin/bash
# The tests of the changed parts, on Linux.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=ON > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-test-group-script-format pulp-test-cli-sdk-tarball-filename pulp-test-group-cap-format -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
bad=0; t() { echo "=== $1"; xvfb-run -a "$(find build -name "$1" -type f -perm -u+x | head -1)" "${@:2}" > ../t.log 2>&1 || { bad=1; tail -50 ../t.log; }; tail -4 ../t.log; }
t pulp-test-group-script-format '[view-bridge]'; t pulp-test-cli-sdk-tarball-filename; t pulp-test-group-cap-format
echo "=== embed"; ctest --test-dir build -R 'cmake-ui-script-embed' --no-tests=error --output-on-failure 2>&1 | tail -8 || bad=1
grep -qa PULP_PARTIAL_REPAINT "$(find build -name libpulp-view-tooling.a | head -1)" && echo "a dev build keeps the partial-repaint switch" || bad=1
echo "=== rust"; (cd experimental/pulp-rs && cargo test --quiet install:: 2>&1 | tail -15) || bad=1
exit $bad
