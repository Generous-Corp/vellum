#!/bin/bash
# The Linux links and dialogs, and `pulp create` without git-lfs, by themselves.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=ON > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-test-linux-native-dialogs pulp-test-platform-dialog-delivery pulp-test-platform-host-run-loop pulp-test-group-core-platform pulp-test-cli-project-command pulp-cli -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
exe() { find build -name "$1" -type f -perm -u+x | head -1; }
bad=0
t() { local n=$1 rc=0; shift; echo; echo "=== $n $*"; dbus-run-session -- "$(exe "$n")" "$@" > ../t.log 2>&1 || rc=$?; tail -14 ../t.log; [ $rc = 0 ] || { echo "FAILED $n: exit $rc"; tail -60 ../t.log; bad=1; }; }
t pulp-test-linux-native-dialogs; grep -qi skipped ../t.log && { echo "a dialog test was skipped"; bad=1; }
t pulp-test-platform-dialog-delivery; t pulp-test-platform-host-run-loop; t pulp-test-group-core-platform "[file-dialog],[dbus]"
t pulp-test-cli-project-command "[doctor]"
echo; echo "=== pulp create in a clean container without git-lfs"
docker run --rm -i -v "$PWD/build:/b:ro" ubuntu:24.04 bash -uo pipefail <<'IN' || bad=1
export DEBIAN_FRONTEND=noninteractive; apt-get update -qq
apt-get install -y -qq build-essential cmake git curl ca-certificates libasound2-dev libjack-jackd2-0 libfontconfig-dev libx11-dev libxext6 libsm6 libice6 libdbus-1-3 >/dev/null 2>&1
! command -v git-lfs || { echo "git-lfs is present"; exit 1; }
cpp=$(find /b -name pulp-cpp -type f | head -1); git config --global user.name probe; git config --global user.email probe@example.invalid
mkdir /w; cd /w; "$cpp" create demo --no-build > out.txt 2>&1; echo "exit $?"; head -8 out.txt; tail -5 out.txt
grep -q "Environment OK" out.txt && grep -q "git-lfs" out.txt
IN
exit $bad
