#!/bin/bash
# The clean-machine test with both CLIs, the installer and the CMake files from the patch.
set -euo pipefail
R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; mkdir -p a cli sdk; curl -fsSL $R/SHA256SUMS -o S
curl -fsSL $R/pulp-windows-x64.zip -o pulp-windows-x64.zip; curl -fsSL $R/pulp-sdk-windows-x64.tar.gz -o pulp-sdk-windows-x64.tar.gz
grep -E ' (pulp-windows-x64.zip|pulp-sdk-windows-x64.tar.gz)$' S | sha256sum -c -
/c/Windows/System32/tar.exe -xf pulp-windows-x64.zip -C cli; ls cli; tar xzf pulp-sdk-windows-x64.tar.gz -C sdk
cd pulp; cmake -S . -B build -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
for t in pulp-windows-std-exceptions pulp-cli pulp-rust-cli pulp-test-cli-configure-defaults ${EXTRA:-}; do cmake --build build --config Release --parallel 4 --target $t > ../build.log 2>&1 || { echo "FAILED $t"; grep -E "error" ../build.log | head -20; exit 1; }; done
"$(find build -name pulp-test-cli-configure-defaults.exe | head -1)" '[configure-defaults]' | tail -3
for t in ${EXTRA:-}; do "$(find build -name $t.exe | head -1)" | tail -3; done
find build experimental -name 'pulp.exe' -o -name 'pulp-cpp.exe' | tee ../built.txt
v=$("$(grep pulp-cpp.exe ../built.txt | head -1)" version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1); echo "version $v"
cp "$(grep '/pulp.exe' ../built.txt | head -1)" ../cli/pulp.exe; cp "$(grep pulp-cpp.exe ../built.txt | head -1)" ../cli/pulp-cpp.exe
cd ..; cp pulp/tools/cmake/PulpPluginFormats.cmake "$(find sdk -name PulpPluginFormats.cmake | head -1)"; echo "$v" > sdk/pulp-sdk/version.txt
tar czf a/sdk.tgz -C sdk pulp-sdk; powershell -NoProfile -Command "Compress-Archive cli/* a/cli.zip"; ls -l a
