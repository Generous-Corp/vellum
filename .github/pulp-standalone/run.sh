#!/bin/bash
# Build the standalone's SDL suites from public Pulp plus the patch, run them,
# then break the window and require the native test to fail.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
base=d8441b6eaf0ef29e77f034f41aaeb2f1ca03c9b9
native="the standalone hosts a real child window"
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
control() { # name file old new: the native test must run and fail
  echo "=== control: $1"
  replace "$2" "$3" "$4"
  build control
  rc=0; ctest --test-dir build -R "$native" --no-tests=error -V > ctest-control.log 2>&1 || rc=$?
  cut -c1-300 ctest-control.log | tail -45
  git checkout -q -- "$2"
  test $rc -ne 0
  grep -qE "tests failed out of" ctest-control.log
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
    "if (echo || width < 1 || height < 1)" "if (echo || width > 0 || height < 1)"
  if [ "${RUNNER_OS:-}" = Windows ]; then
    control "no frames while the window is moved" ${P}_window.cpp \
      "            live.frame_();" "            (void)live;"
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
commits)
  # Each commit below the last one, by itself: it must build and pass.
  for i in 1 2 3 4; do
    git reset -q --hard "$base"
    git apply --index "$here/commit-$i.patch"
    test "$(git write-tree)" = "$(tr -d '\r\n' < "$here/commit-$i.tree")"
    targets=(pulp-test-standalone-contract-editor-sdl)
    [ $i = 3 ] && targets+=(pulp-test-group-core-standalone)
    cmake --build build --parallel 4 --target "${targets[@]}" -- -k 0 > "commit-$i.log" 2>&1 || {
      grep -nE "error|FAILED|undefined|unresolved" "commit-$i.log" | cut -c1-400 | head -40; exit 1; }
    for t in "${targets[@]}"; do
      exe=$(find build/test \( -name "$t" -o -name "$t.exe" \) -type f | head -1)
      filter=(); [ "$t" = pulp-test-group-core-standalone ] && filter=('[standalone-editor-rules]')
      PULP_TEST_OFFSCREEN=1 "$exe" ${filter[@]+"${filter[@]}"} > "commit-$i-run.log" 2>&1 || { tail -40 "commit-$i-run.log"; exit 1; }
      echo "=== commit $i, $t: $(grep -E '^All tests' "commit-$i-run.log")"
    done
  done ;;
esac
