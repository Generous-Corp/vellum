#!/bin/bash
# The Windows plug-in host with and without development switches: what the
# object names, and the attachment test in both builds.
set -uo pipefail
cd pulp; bad=0
for dev in $DEV; do
 cmake -S . -B b$dev -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_DEV_BUILD=$dev -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
 cmake --build b$dev --config Release --parallel 4 --target pulp-view-tooling > ../build.log 2>&1 || { echo "FAILED"; grep -E "error C|LNK" ../build.log | head; exit 1; }
 obj=$(find b$dev -name plugin_view_host_win.obj | head -1); echo "$dev: $obj"
 for n in PULP_PARTIAL_REPAINT PULP_TEST_FORCE_WIN_FRAME_TIMER_FAILURE; do if grep -qa $n "$obj"; then echo "  names $n"; [ $dev = ON ] || bad=1; else echo "  does not name $n"; [ $dev = OFF ] || bad=1; fi; done
done
for dev in $DEV; do
 cmake --build b$dev --config Release --target pulp-windows-std-exceptions > /dev/null
 cmake --build b$dev --config Release --parallel 4 --target pulp-test-plugin-view-host-factory > ../build.log 2>&1 || { echo "FAILED test $dev"; grep -E "error" ../build.log | head; bad=1; continue; }
 echo "=== attachment test, PULP_DEV_BUILD=$dev"; "$(find b$dev -name pulp-test-plugin-view-host-factory.exe | head -1)" 'Windows attached editor requires detach*' | tail -12
 [ "${PIPESTATUS[0]}" = 0 ] || bad=1
 echo "=== the same with the software GPU, for information"; PULP_WINDOWS_ALLOW_SOFTWARE_GPU=1 "$(find b$dev -name pulp-test-plugin-view-host-factory.exe | head -1)" 'Windows attached editor requires detach*' | tail -20
done
exit $bad
