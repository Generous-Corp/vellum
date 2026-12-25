#!/bin/bash
# The unload test with the fix, then again without the editor's hold on the
# platform fonts, where it has to fail. Run from a cl environment.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=ON \
  -DFETCHCONTENT_BASE_DIR="$PWD/fc" -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
b() { cmake --build build --parallel 4 --target "$@" -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|unresolved|ninja:" ../build.log | cut -c1-400 | head -40; return 1; }; }
run() { ctest --test-dir build -R '^font-unload-windows$' --no-tests=error --output-on-failure -V 2>&1 | cut -c1-300 | tail -40; }
echo "##### with the fix"
b pulp-test-font-unload-host pulp-test-group-canvas-text pulp-test-group-script-format
bad=0
run || { echo "NOT: the unload test fails with the fix"; bad=1; }
canvas=$(find build -name pulp-test-group-canvas-text.exe -type f | head -1)
format=$(find build -name pulp-test-group-script-format.exe -type f | head -1)
timeout 600 "$canvas" "[lifetime]" || bad=1
# One line per failure, then the totals.
suites() { timeout 900 "$canvas" -r compact 2>&1 | grep -E ': failed|test cases|assertions' | cut -c1-300 | tail -20; a=${PIPESTATUS[0]}
           timeout 900 "$format" -r compact 2>&1 | grep -E ': failed|test cases|assertions' | cut -c1-300 | tail -20; [ "$a" = 0 ] && [ "${PIPESTATUS[0]}" = 0 ]; }
suites || bad=1
echo "##### control: no editor hold on the fonts"
sed -i '/^ *font_use_\.emplace();/d' core/format/src/view_bridge.cpp
test -n "$(git diff --stat)"
b pulp-test-font-unload-host
if run; then echo "NOT: control passed, the test cannot fail"; bad=1; else echo "ok: control failed as expected"; fi
git checkout -q -- core
echo "##### the same groups without the patch, for comparison"
git apply -R --index "$GITHUB_WORKSPACE/.github/pulp-font-unload/pulp.patch"
b pulp-test-group-canvas-text pulp-test-group-script-format
suites || echo "the unpatched base fails these too"
exit $bad
