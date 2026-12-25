#!/bin/bash
# All Windows fixes together: the released SDK with the patched libraries, CMake
# files and headers, a release build of both CLIs, then the clean-machine test.
set -euo pipefail
R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; mkdir -p a cli sdk; curl -fsSL $R/SHA256SUMS -o S
curl -fsSL $R/pulp-windows-x64.zip -o pulp-windows-x64.zip; curl -fsSL $R/pulp-sdk-windows-x64.tar.gz -o pulp-sdk-windows-x64.tar.gz
grep -E ' (pulp-windows-x64.zip|pulp-sdk-windows-x64.tar.gz)$' S | sha256sum -c -
T=/c/Windows/System32/tar.exe; $T -xf pulp-windows-x64.zip -C cli; $T -xzf pulp-sdk-windows-x64.tar.gz -C sdk
cd pulp; git diff --name-only HEAD -- core/format/include core/render/include tools/cmake > ../changed
cmake -S . -B build -DPULP_BUILD_TESTS=ON -DPULP_DEV_BUILD=OFF -DPULP_BUILD_EXAMPLES=OFF -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
for t in pulp-windows-std-exceptions pulp-cli pulp-rust-cli pulp-view-tooling pulp-format-core pulp-render pulp-test-ship-artifact-scan-guard; do cmake --build build --config Release --parallel 4 --target $t > ../build.log 2>&1 || { echo "FAILED $t"; grep -E "error" ../build.log | head -20; exit 1; }; done
"$(find build -name pulp-test-ship-artifact-scan-guard.exe | head -1)" | tail -3
find build experimental -name 'pulp.exe' -o -name 'pulp-cpp.exe' | tee ../built.txt
v=$("$(grep pulp-cpp.exe ../built.txt | head -1)" version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1); echo "version $v"
cp "$(grep '/pulp.exe' ../built.txt | head -1)" ../cli/pulp.exe; cp "$(grep pulp-cpp.exe ../built.txt | head -1)" ../cli/pulp-cpp.exe
s=../sdk/pulp-sdk; names='PULP_(DEV_HOT_RELOAD|PARTIAL_REPAINT|SKP_CAPTURE_DIR|TEST_FORCE_WIN_FRAME_TIMER_FAILURE)'
echo "=== released libraries that name a switch"; libs=$(grep -laE "$names" $(find $s -name '*.lib') || true); echo "$libs"
for l in $libs; do n=$(find build -name "$(basename $l)" | head -1); [ -n "$n" ] || { echo "no build of $l"; continue; }; cp "$n" "$l"; done
echo "=== after the patch"; grep -laE "$names" $(find $s -name '*.lib') || echo none
while read -r f; do case $f in core/*/include/*) cp "$f" "$s/include/${f#core/*/include/}";; tools/cmake/*) n=$(find $s/lib/cmake -name "$(basename $f)" | head -1); [ -z "$n" ] || cp "$f" "$n";; esac; done < ../changed
echo "$v" > $s/version.txt; cd ..; $T -czf a/pulp-sdk-windows-x64.tar.gz -C sdk pulp-sdk; powershell -NoProfile -Command "Compress-Archive cli/* a/pulp-windows-x64.zip"; ls -l a
