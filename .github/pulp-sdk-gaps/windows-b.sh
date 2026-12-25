#!/bin/bash
# The Linux half alone must still build on Windows and behave as before there.
set -uo pipefail
cd pulp
cmake -S . -B build -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=OFF -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
for t in pulp-test-platform-dialog-delivery pulp-test-group-core-platform; do
  cmake --build build --config Release --parallel 4 --target $t > ../build.log 2>&1 || { grep -E "error" ../build.log | head -20; exit 1; }
  a=(); [ $t != pulp-test-group-core-platform ] || a=("[file-dialog]")
  echo; echo "##### $t"; timeout 180 "$(find build -name $t.exe -type f | head -1)" ${a[@]+"${a[@]}"} 2>&1 | tail -45; done
exit 0
