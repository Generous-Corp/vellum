#!/bin/bash
# `pulp create`, `pulp build`, `pulp ship package` against the released SDK, first
# as it is, then with the two libraries, headers and CMake files of the patch.
# An SDK built outside a release is refused for packaging, so the released one is
# the base and only what the patch changes is replaced in it.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
names='PULP_DEV_HOT_RELOAD|PULP_PARTIAL_REPAINT'
cd pulp; git diff --name-only HEAD -- core/format integrations tools/cmake | grep -v tests/ > ../changed; cat ../changed
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_PROFILE=release > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-format-core pulp-view-tooling pulp-cli > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
cd ..; R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; mkdir -p cli w; curl -fsSL $R/SHA256SUMS -o S
curl -fsSL $R/pulp-linux-x64.tar.gz -O; curl -fsSL $R/pulp-sdk-linux-x64.tar.gz -O; grep -E ' (pulp-linux-x64|pulp-sdk-linux-x64).tar.gz$' S | sha256sum -c - || exit 1; tar xzf pulp-linux-x64.tar.gz -C cli
old=$(find "$PWD/cli" -name pulp -type f | head -1); new=$(find "$PWD/pulp/build" -name pulp-cpp -type f -perm -u+x | head -1)
git config --global user.name probe; git config --global user.email probe@example.invalid
cd w; "$old" create demo --no-build > create.log 2>&1 || { tail -30 create.log; exit 1; }; cd demo
echo "=== control: the released SDK"; "$old" build > ../b0.log 2>&1 || { tail -30 ../b0.log; exit 1; }
"$old" ship package --version 1.0.0 > ../p0.log 2>&1; echo "exit $?"; grep -E 'devenv|refusing|scan' ../p0.log
S=$(readlink -f ~/.pulp/sdk/1.309.0); echo "libraries that name a switch:"; grep -laE "$names" $(find $S -name '*.a'); 
echo "=== the released SDK with the patch"
for l in $(grep -laE "$names" $(find $S -name '*.a')) $S/lib/libpulp-format-core.a; do n=$(find ../../pulp/build -name "$(basename $l)" | head -1); echo "$(basename $l) <- $n"; cp "$n" "$l"; done
for f in core/format/include/pulp/format/editor_assets.hpp core/format/include/pulp/format/editor_ui_source.hpp; do cp ../../pulp/$f $S/include/pulp/format/; done
cp ../../pulp/tools/cmake/{PulpPlugin,PulpUiAssets}.cmake $S/lib/cmake/Pulp/; grep -laE "$names" $(find $S -name '*.a') && echo "still named"
mv build build-old; mv build-ship build-ship-old; bad=0
"$old" build > ../b.log 2>&1 || { grep -E 'error|undefined' ../b.log | head -20; tail -10 ../b.log; exit 1; }
"$old" ship package --version 1.0.0 > ../p1.log 2>&1; rc=$?; echo "ship package exit $rc"; [ $rc = 0 ] || { bad=1; tail -20 ../p1.log; }
grep -E 'scan|Created|\.deb' ../p1.log; grep 'scan clean' ../p1.log | grep -q dev-env-off || { echo "the scan did not run"; bad=1; }; ls -l artifacts
scan() { find "$1" -type f \( -name '*.so' -o -name '*.clap' -o -name demo \) | while read -r f; do echo "$(grep -aoE "$names" "$f" | sort -u | tr '\n' ' ') : $f"; done; }
echo "--- plain pulp build (development)"; scan build; echo "(this C++ editor has no script to reload)"
echo "--- shipping build"; scan build-ship | tee ../rel; grep -q '^PULP' ../rel && bad=1
mkdir ../deb; for d in artifacts/*.deb; do dpkg-deb -x "$d" ../deb; dpkg-deb -c "$d" | grep -E 'so|clap' ; done; echo "--- in the package"; scan ../deb | tee ../pkg; [ -s ../pkg ] || bad=1; grep -q '^PULP' ../pkg && bad=1
echo "=== the same plug-in with a scripted editor"
mkdir -p ui; cp "$here/main.js" ui/; sed -i 's|^\( *\)PLUGIN_NAME |\1UI_SCRIPT "ui/main.js"\n&|' CMakeLists.txt; grep -n UI_SCRIPT CMakeLists.txt || bad=1; rm -rf ../deb artifacts
"$old" build > ../b2.log 2>&1 || { grep -E 'error|undefined|Error' ../b2.log | head -20; tail -10 ../b2.log; exit 1; }
echo "--- plain pulp build (development)"; scan build | tee ../dev; grep -q '^PULP_DEV_HOT_RELOAD' ../dev || bad=1
"$old" ship package --version 1.0.0 > ../p2.log 2>&1; rc=$?; echo "ship package exit $rc"; [ $rc = 0 ] || { bad=1; tail -20 ../p2.log; }; grep -E 'scan|Created' ../p2.log
mkdir ../deb; dpkg-deb -x artifacts/*.deb ../deb; echo "--- in the package"; scan ../deb | tee ../pkg; [ -s ../pkg ] || bad=1; grep -q '^PULP' ../pkg && bad=1
exit $bad
