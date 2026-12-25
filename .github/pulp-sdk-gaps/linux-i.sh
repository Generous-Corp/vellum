#!/bin/bash
# The capture test in a build without development switches, the scanner's own
# test on Linux, and the scanner over a real packaged and stripped plug-in.
set -uo pipefail
R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; bad=0; root=$PWD
cd pulp; cmake -S . -B b -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_DEV_BUILD=OFF > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build b --parallel 4 --target pulp-test-skia-surface pulp-release-artifact-fixtures > ../build.log 2>&1 || { grep -nE "error|FAILED" ../build.log | head -20; exit 1; }
t=$(find b -name pulp-test-skia-surface -type f | head -1); echo "=== capture test, PULP_DEV_BUILD=OFF"; "$t" 'maybe_capture_skp_from_env*' -s | grep -E 'development|is_empty|passed|failed|ignored' || bad=1; "$t" 'maybe_capture_skp_from_env*' > /dev/null || bad=1
strings -a "$t" | grep -c '\[skp-capture\] wrote' ; echo "=== scanner test"; ctest --test-dir b -R 'release-artifact-scan-negative-control' -V | tail -8; ctest --test-dir b -R 'release-artifact-scan-negative-control' > /dev/null || bad=1
cd ..; mkdir cli w; curl -fsSL $R/pulp-linux-x64.tar.gz | tar xz -C cli; p=$(find "$PWD/cli" -name pulp -type f | head -1); git config --global user.name probe; git config --global user.email probe@example.invalid
cd w; "$p" create demo > create.log 2>&1 || { tail -20 create.log; exit 1; }; cd demo; "$p" ship package --version 1.0.0 --skip-artifact-scan > ../p.log 2>&1; echo "package exit $?"
mkdir ../deb; dpkg-deb -x artifacts/*.deb ../deb
find ../deb -type f \( -name '*.so' -o -name '*.clap' \) | while read -r f; do echo "=== $f"; file "$f" | grep -oE '(not )?stripped'; cp "$f" ../s.so; strip ../s.so; echo "exports: $(nm -D --defined-only ../s.so | wc -l)"
 for x in "$f" ../s.so; do cmake "-DBIN=$(readlink -f $x)" "-DGATES=dev-env-off;reload-ship;bridge-exec-off;tracing-off" -P "$root/pulp/tools/cmake/PulpReleaseArtifactScan.cmake" 2>&1 | grep -E '\((symbol|string)\)|absent|UNCHECKED'; echo "-- end of $x"; done; done
exit $bad
