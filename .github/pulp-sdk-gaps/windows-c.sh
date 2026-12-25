#!/bin/bash
# Git Bash: the CLI must unpack the SDK although GNU tar is first on PATH. The
# plug-in host in both forms, development and release.
set -uo pipefail
echo "tar on PATH: $(command -v tar): $(tar --version | head -1)"
R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; mkdir -p cli w; curl -fsSL $R/pulp-windows-x64.zip -o cli.zip; /c/Windows/System32/tar.exe -xf cli.zip -C cli
old=$(find "$PWD/cli" -name pulp.exe | head -1); git config --global user.name probe; git config --global user.email probe@example.invalid
echo "=== control: the released CLI"; (cd w && "$old" create old --no-build 2>&1 | tail -6)
cd pulp; bad=0; (cd experimental/pulp-rs && cargo test --quiet install:: 2>&1 | tail -6) || bad=1
for dev in OFF ON; do
 cmake -S . -B b$dev -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_DEV_BUILD=$dev -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
 cmake --build b$dev --config Release --parallel 4 --target pulp-view-tooling > ../build.log 2>&1 && echo "built pulp-view-tooling PULP_DEV_BUILD=$dev" || { echo "FAILED"; grep -E "error C|LNK" ../build.log | head; bad=1; }
 obj=$(find b$dev -name plugin_view_host_win.obj | head -1); echo "$dev: $obj names PULP_PARTIAL_REPAINT $(grep -aoc PULP_PARTIAL_REPAINT "$obj") times (lines)"
done
for t in pulp-cli pulp-test-cli-sdk-tarball-filename pulp-test-cli-fetchcontent-cache; do cmake --build bOFF --config Release --parallel 4 --target $t > ../build.log 2>&1 && echo "built $t" || { echo "FAILED $t"; grep -E "error C|error LNK|fatal|std-exceptions" ../build.log | head -20; bad=1; }; done
"$(find bOFF -name pulp-test-cli-fetchcontent-cache.exe | head -1)" | tail -4 || bad=1
"$(find bOFF -name pulp-test-cli-sdk-tarball-filename.exe | head -1)" | tail -4 || bad=1
new=$(find "$PWD/bOFF" -name pulp-cpp.exe | head -1); cd ../w; s=$SECONDS; "$new" create new --no-build > new.log 2>&1; rc=$?; grep -v '^$' new.log | tail -12; echo "exit $rc after $((SECONDS-s)) s"; [ $rc = 0 ] && [ -f new/CMakeLists.txt ] || bad=1
exit $bad
