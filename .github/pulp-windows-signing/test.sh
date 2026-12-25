#!/bin/bash
# The signing tests and the CLI on Windows. Run from a cl environment.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=OFF \
  -DFETCHCONTENT_BASE_DIR="$PWD/fc" -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-test-windows-signing pulp-cli -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|unresolved|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
test=$(find build -name pulp-test-windows-signing.exe -type f | head -1)
timeout 300 "$test" 2>&1 | tail -30
