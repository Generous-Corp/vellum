#!/bin/bash
# Git Bash: the CLI must unpack the SDK although GNU tar is first on PATH.
set -uo pipefail
echo "tar on PATH: $(command -v tar): $(tar --version | head -1)"
R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; mkdir -p cli w; curl -fsSL $R/pulp-windows-x64.zip -o cli.zip; unzip -q cli.zip -d cli
old=$(find "$PWD/cli" -name pulp.exe | head -1); git config --global user.name probe; git config --global user.email probe@example.invalid
echo "=== control: the released CLI"; (cd w && "$old" create old --no-build 2>&1 | tail -6)
cd pulp; (cd experimental/pulp-rs && cargo test --quiet install:: 2>&1 | tail -12)
cmake -S . -B build -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
grep -iE 'gpu|skia' ../configure.log | head -5
bad=0; for t in pulp-cli pulp-test-cli-sdk-tarball-filename pulp-view-tooling; do cmake --build build --config Release --parallel 4 --target $t > ../build.log 2>&1 && echo "built $t" || { echo "FAILED $t"; grep -E "error" ../build.log | head -20; bad=1; }; done
"$(find build -name pulp-test-cli-sdk-tarball-filename.exe | head -1)" | tail -4 || bad=1
new=$(find "$PWD/build" -name pulp-cpp.exe | head -1); cd ../w; "$new" create new --no-build > new.log 2>&1; rc=$?; grep -v '^$' new.log | tail -25; echo "exit $rc"; [ $rc = 0 ] && [ -f new/CMakeLists.txt ] || bad=1
exit $bad
