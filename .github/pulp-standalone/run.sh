#!/bin/bash
# Build the standalone's SDL suites from public Pulp plus the patch, run them,
# then break the window and require the native test to fail.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
base=776e51362667fe63f4324a764d55068ef97b300e
native="the SDL window hosts a real child window"
P=core/format/src/standalone_contract_editor_sdl
step=$1
if [ "$step" = fetch ]; then
  git clone -q --filter=blob:none https://github.com/Generous-Corp/pulp pulp
  cd pulp
  git checkout -q "$base"
  git apply --index "$here/standalone.patch"
  tree=$(git write-tree); echo "tree $tree, reviewed tree $(cat "$here/tree")"
  test "$tree" = "$(tr -d '\r\n' < "$here/tree")"
  ./setup.sh --ci --deps-only > setup.log 2>&1 || { tail -60 setup.log; exit 1; }
  exit 0
fi
cd pulp
build() { # log name
  cmake --build build --parallel 4 --target pulp-test-standalone-contract-editor-sdl \
    pulp-test-standalone-contract-editor-sdl-native -- -k 0 > "$1.log" 2>&1 || {
    grep -nE "error|FAILED|undefined|unresolved|ninja:" "$1.log" | cut -c1-400 | head -40; tail -30 "$1.log" | cut -c1-400; return 1; }
}
configure() { # build dir, extra arguments
  dir=$1; shift
  cmake -S . -B "$dir" -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF "$@" \
    > "$dir-configure.log" 2>&1 || { tail -80 "$dir-configure.log"; return 1; }
}
replace() { # file old new
  python3 - "$@" <<'PY'
import sys
p, old, new = sys.argv[1:]
s = open(p, encoding="utf-8", newline="").read()
assert s.count(old) == 1, (old, s.count(old))
open(p, "w", encoding="utf-8", newline="").write(s.replace(old, new))
PY
}
control() { # name file old new [step]: the native test must run and fail, at that step
  echo "=== control: $1"
  replace "$2" "$3" "$4"
  build control
  rc=0; ctest --test-dir build -R "$native" --no-tests=error -V > ctest-control.log 2>&1 || rc=$?
  cut -c1-300 ctest-control.log | tail -45
  git checkout -q -- "$2"
  test $rc -ne 0
  grep -qE "tests failed out of" ctest-control.log
  last=$(grep -oE "step: .*" ctest-control.log | tail -1 | tr -d '\r'); echo "=== last $last"
  [ -z "${5:-}" ] || test "$last" = "step: $5"
  echo "=== control failed as it must: $1"
}
case $step in
build)
  if [ "${RUNNER_OS:-}" = Windows ]; then
    configure build -DFETCHCONTENT_BASE_DIR="$PWD/fc" -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl
  else configure build; fi
  # What the patch changes is in the index, so `git checkout -- file` undoes a control.
  build fixed ;;
test)
  exe=$(find build/test \( -name pulp-test-standalone-contract-editor-sdl -o -name pulp-test-standalone-contract-editor-sdl.exe \) -type f | head -1)
  PULP_TEST_OFFSCREEN=1 "$exe" 2>&1 | tail -30
  ctest --test-dir build -R "$native" --no-tests=error -V 2>&1 | cut -c1-400 ;;
controls)
  control "the editor is not told of a resize" ${P}_window.cpp \
    "if (echo || width < 1 || height < 1)" "if (echo || width > 0 || height < 1)" "the child follows the window"
  if [ "${RUNNER_OS:-}" = Windows ]; then
    control "no frames while the window is moved" ${P}_window.cpp \
      "            live.frame_(event->window.windowID);" "            (void)live;" \
      "the editor ticks while the user moves the window"
    control "minimized settings are only raised" ${P}_window.cpp \
      "SDL_RestoreWindow(window_);" "{}" "the shortcut brings minimized settings back"
  else
    control "Ctrl shortcuts are not taken" ${P}_events.cpp \
      "        if (!event.is_repeat && item.action)" "        if (false)"
    echo "=== control: libXtst is missing"
    sudo apt-get remove -y libxtst-dev > /dev/null
    configure build-noxtst
    if ctest --test-dir build-noxtst -R sdl-native-needs-libxtst --no-tests=error > noxtst.log 2>&1; then exit 1; fi
    cat noxtst.log
    grep -q "tests failed out of" noxtst.log
    sudo apt-get install -y -qq libxtst-dev > /dev/null
  fi ;;
consumer)
  # Install the SDK, hide the checkout, and build and run a project outside it.
  if [ "$2" = vellum ]; then
    # What Vellum's adapter still needs on Linux and is not on main yet.
    git apply "$here/adapter-1.patch"
    # Pulp's Vellum-mode install under CMake 3, and its CLI under MSVC.
    git apply "$here/adapter-3.patch" "$here/adapter-4.patch" "$here/adapter-5.patch" "$here/adapter-6.patch"
    args=(-DPULP_BUILD_TESTS=OFF -DPULP_ENABLE_GPU=ON -DVellum_DIR="$VELLUM_DIR"
      -DPULP_ENABLE_PULP_VELLUM=ON -DPULP_ENABLE_PULP_VELLUM_AUDIO=ON -DPULP_ENABLE_PULP_VELLUM_GRAPH=ON
      -DPULP_ENABLE_PULP_VELLUM_COMPONENTS=ON -DPULP_UI_FROM_VELLUM_IN_TREE=ON)
  else args=(-DPULP_BUILD_TESTS=OFF -DPULP_ENABLE_GPU=OFF); fi
  [ "${RUNNER_OS:-}" = Windows ] && args+=(-DFETCHCONTENT_BASE_DIR="$PWD/fc" -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl)
  configure build-sdk "${args[@]}"
  grep -E "UI from Vellum|SDL3 enabled" build-sdk-configure.log | head -5 || true
  grep -c standalone_contract_editor_sdl_window build-sdk/build.ninja
  cmake --build build-sdk --parallel 4 --target pulp-sdk-install-dependencies -- -k 0 > sdk.log 2>&1 || {
    grep -nE "error|FAILED|undefined|unresolved" sdk.log | cut -c1-400 | head -40; exit 1; }
  work=$(cd .. && pwd)/outside; mkdir -p "$work"
  [ "${RUNNER_OS:-}" = Windows ] && work=$(cygpath -m "$work")
  cmake --install build-sdk --prefix "$work/sdk" > install.log 2>&1 || { tail -40 install.log; exit 1; }
  cmake --version | head -1; grep -i provenance install.log || true; tail -2 install.log
  cp -R "$here/consumer" "$work/src"
  cd "$work"
  mv ../pulp ../pulp-hidden || { echo "NOT HIDDEN: the checkout is still in place"; exit 1; }
  compilers=(); [ "${RUNNER_OS:-}" = Windows ] && compilers=(-DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl)
  cmake -S src -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH="$work/sdk" -DCONSUMER_MODE="$2" \
    ${compilers[@]+"${compilers[@]}"} 2>&1 | tail -30
  cmake --build build 2>&1 | tail -40 | cut -c1-600
  exe=$(find build -type f \( -name "*ConsumerApp*" -o -name "Consumer App*" \) \( -name "*.exe" -o -perm -u+x ! -name "*.*" \) | head -1)
  echo "app: $exe"
  export PULP_AUDIO_DEVICE=null
  unset CI # with it set, the app is a screenshot tool and opens no window
  run=(); [ "${RUNNER_OS:-}" = Linux ] && run=(xvfb-run -a)
  for n in 1 2; do
    timeout 120 ${run[@]+"${run[@]}"} "$exe" > "run-$n.log" 2>&1 || { cat "run-$n.log"; echo "run $n failed"; exit 1; }
    echo "=== run $n"; cat "run-$n.log"
  done
  grep -q "native window: yes, saved value 0.25" run-1.log
  grep -q "native window: yes, saved value 0.75" run-2.log
  grep -q "detached after" run-2.log
  # The app's own settings form: opened, applied and seen by the app.
  grep -q "form: 256 to 512 applied: yes, audio running: yes" run-1.log
  grep -q "app: buffer 512" run-1.log
  [ "$2" = vellum ] || exit 0
  find_app() { find "$work/build" -type f \( -name "$1.exe" -o -name "$1" -perm -u+x \) | head -1; }
  vellum_app=$(find_app "Vellum App"); text_app=$(find_app "Text App"); echo "vellum apps: $vellum_app, $text_app"
  [ -n "$vellum_app" ] && [ -n "$text_app" ] || { find "$work/build" -maxdepth 2 -type f; exit 1; }
  failed=0
  if [ "${RUNNER_OS:-}" = Windows ]; then
    drive() { powershell -NoProfile -ExecutionPolicy Bypass -File "$here/drive.ps1" "$(cygpath -w "$1")" "$(cygpath -w "$work")" "$2"; }
    drive "$vellum_app" wheel || failed=1
    drive "$vellum_app" again || failed=1
    drive "$text_app" text || failed=1
  else
    "$here/drive.sh" "$vellum_app" "$work" || failed=1
    "$here/drive-text.sh" "$text_app" "$work" || failed=1
  fi
  exit $failed ;;
commits)
  # Each commit below the last one, by itself: it must build and pass.
  for i in 1 2 3 4 5 6 7 8 9 10; do
    git reset -q --hard "$base"
    git apply --index "$here/commit-$i.patch"
    test "$(git write-tree)" = "$(tr -d '\r\n' < "$here/commit-$i.tree")"
    targets=(pulp-test-standalone-contract-editor-sdl)
    [ $i = 2 ] && targets=(pulp-test-group-core-standalone)
    { [ $i = 3 ] || [ $i = 4 ] || [ $i = 8 ] || [ $i = 9 ]; } && targets+=(pulp-test-group-core-standalone)
    cmake --build build --parallel 4 --target "${targets[@]}" -- -k 0 > "commit-$i.log" 2>&1 || {
      grep -nE "error|FAILED|undefined|unresolved" "commit-$i.log" | cut -c1-400 | head -40; exit 1; }
    for t in "${targets[@]}"; do
      exe=$(find build/test \( -name "$t" -o -name "$t.exe" \) -type f | head -1)
      filter=(); [ "$t" = pulp-test-group-core-standalone ] && filter=('[standalone-editor-rules],[settings-form]')
      PULP_TEST_OFFSCREEN=1 "$exe" ${filter[@]+"${filter[@]}"} > "commit-$i-run.log" 2>&1 || { tail -40 "commit-$i-run.log"; exit 1; }
      echo "=== commit $i, $t: $(grep -E '^All tests' "commit-$i-run.log")"
    done
    [ $i = 10 ] || continue
    # The native test by itself, before the switch.
    cmake --build build --parallel 4 --target pulp-test-standalone-contract-editor-sdl-native -- -k 0 > native.log 2>&1 || { tail -40 native.log; exit 1; }
    ctest --test-dir build -R "$native" --no-tests=error -V > native-run.log 2>&1 || { tail -60 native-run.log; exit 1; }
    echo "=== commit $i, native: $(grep 'tests passed' native-run.log)"
  done ;;
esac
