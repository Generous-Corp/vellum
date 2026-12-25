#!/bin/bash
# Builds the changed suites and the CLI on Linux and runs them.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF \
  -DPULP_ENABLE_GPU=ON > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
grep -i "jack" ../configure.log
targets="pulp-test-linux-native-dialogs pulp-test-platform-dialog-delivery pulp-test-platform-host-run-loop pulp-test-group-core-platform
  pulp-test-linux-packaging pulp-test-nsis-installer pulp-cli pulp-test-cli-ship-shellout"
jack="pulp-test-jack-device pulp-test-group-app-audio"
b() { cmake --build build --parallel 4 --target "$@" -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; return 1; }; }
b $targets $jack
exe() { find build -name "$1" -type f -perm -u+x | head -1; }
bad=0
t() { local n=$1; shift; echo; echo "=== $n $*"; "$(exe "$n")" "$@" > ../t.log 2>&1 && rc=0 || rc=$?; tail -${LINES_SHOWN:-12} ../t.log; [ $rc = 0 ] || { echo "FAILED $n: exit $rc"; tail -60 ../t.log; bad=1; }; }
export -f exe
echo; echo "=== native dialogs on a private bus"
dbus-run-session -- "$(exe pulp-test-linux-native-dialogs)" -r console --durations yes 2>&1 | tail -60
[ "${PIPESTATUS[0]}" = 0 ] || bad=1
dbus-run-session -- "$(exe pulp-test-linux-native-dialogs)" > ../d.log 2>&1 || bad=1
grep -qi skipped ../d.log && { echo "a dialog test was skipped"; bad=1; }
for n in pulp-test-platform-dialog-delivery pulp-test-platform-host-run-loop pulp-test-linux-packaging pulp-test-nsis-installer; do t $n; done
t pulp-test-group-core-platform "[file-dialog],[dbus]"
echo; echo "=== CLI packaging tests"
ctest --test-dir build -R "pulp ship package on Linux" --no-tests=error --output-on-failure 2>&1 | tail -8 || bad=1
[ "${PIPESTATUS[0]}" = 0 ] || bad=1
t pulp-test-jack-device; t pulp-test-group-app-audio "[timing]"
echo; echo "=== with a JACK server"
jackd -r -d dummy -r 48000 -p 256 > ../jackd.log 2>&1 & server=$!; sleep 3
t pulp-test-jack-device; t pulp-test-group-app-audio "[timing]"
kill $server; wait $server 2>/dev/null || true
grep -h "NEEDED" <(readelf -d "$(exe pulp-cpp)") | tr '\n' ' '; echo
echo; echo "=== pulp ship package, a product name with a space"
cpp=$PWD/$(exe pulp-cpp); s=$RUNNER_TEMP/ship; mkdir -p "$s/build/CLAP"; touch "$s/build/CMakeCache.txt"
echo 'int gain_demo(void){return 0;}' > g.c; gcc -shared -fPIC g.c -o "$s/build/CLAP/Gain Demo.clap" -Wl,--no-as-needed -lasound -lfontconfig; rm g.c
printf 'cmake_minimum_required(VERSION 3.24)\nproject(Gain)\n' > "$s/CMakeLists.txt"; printf '[pulp]\nsdk_version = "1.308.0"\n' > "$s/pulp.toml"
(cd "$s" && "$cpp" ship package --version 1.0.0 && ls -l artifacts)
deb=$(find "$s/artifacts" -name '*.deb'); dpkg-deb --field "$deb"; dpkg-deb --contents "$deb"
dpkg-deb --field "$deb" Depends | grep -q libfontconfig1
sudo dpkg -i "$deb"; test -f "/usr/lib/clap/Gain Demo.clap"; dpkg -L gain-demo; sudo dpkg -r gain-demo; test ! -e "/usr/lib/clap/Gain Demo.clap"
echo; echo "=== and with a version dpkg-deb refuses"
(cd "$s" && "$cpp" ship package --version bad_version 2>&1 | tee ../bad.txt) || true
grep -q "version number does not start with digit" "$RUNNER_TEMP/bad.txt" || { echo "the reason is missing"; bad=1; }
echo; echo "=== control: the library path is passed on"
sed -i 's/unset LD_LIBRARY_PATH\\n/:\\n/' core/platform/platform/linux/open_url_linux.cpp; git diff --stat; test -n "$(git diff --name-only)"
b pulp-test-linux-native-dialogs
if "$(exe pulp-test-linux-native-dialogs)" "[open-url]" > ../c.log 2>&1; then echo "control passed: the test cannot fail"; bad=1; else grep -A3 "with expansion" ../c.log | head -5; echo "failed as it must"; fi
git checkout -q -- core
echo; echo "=== control: a refused answer runs on the dialog's thread"
sed -i 's/ && !state->off_main_thread;/;/' core/platform/src/dialog_internal.hpp; test -n "$(git diff --name-only)"
b pulp-test-linux-native-dialogs
if timeout 60 dbus-run-session -- "$(exe pulp-test-linux-native-dialogs)" "an answer after the host withdrew*" > ../c.log 2>&1; then echo "control passed: the test cannot fail"; bad=1; else grep -A3 "FAILED" ../c.log | head -5; echo "failed as it must"; fi
git checkout -q -- core
exit $bad
