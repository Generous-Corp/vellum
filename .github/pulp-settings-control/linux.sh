#!/bin/bash
# The window tests on a dummy display, the native test on Xvfb with and without
# a window manager, and a picture of the window with its strip.
set -euo pipefail
mkdir -p shots; shots=$PWD/shots; cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=ON \
  -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-test-standalone-contract-editor-sdl pulp-test-standalone-contract-editor-sdl-native -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
window=$(find build -name pulp-test-standalone-contract-editor-sdl -type f | head -1)
native=$(find build -name pulp-test-standalone-contract-editor-sdl-native -type f | head -1)
bad=0
"$window" 2>&1 | tail -20 || bad=1
export native shots
cat > ../native.sh <<'P'
if [ -n "${PULP_TEST_WINDOW_MANAGER:-}" ]; then openbox & sleep 2; fi
( for i in $(seq 40); do sleep 0.25; id=$(xdotool search --name '^Child$' 2>/dev/null | head -1); [ -z "$id" ] || import -window "$id" "$shots/${1}-$(printf %02d $i).png" 2>/dev/null; done ) &
timeout 120 "$native" 2>&1 | grep -v '^\[pulp' | tail -40; rc=${PIPESTATUS[0]}
kill %% 2>/dev/null; exit $rc
P
echo "##### native, bare Xvfb"
timeout 200 xvfb-run -a -s "-screen 0 1024x768x24" bash ../native.sh bare || bad=1
echo "##### native, under a window manager"
PULP_TEST_WINDOW_MANAGER=1 timeout 200 xvfb-run -a -s "-screen 0 1024x768x24" bash ../native.sh wm || bad=1
exit $bad
