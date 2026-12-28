#!/bin/bash
# Repeats each case with a time limit; a hang prints where the program is.
set -uo pipefail
cd "$RUNNER_TEMP"; bin=$PWD/$(cat out/bin); . /etc/os-release; echo "== $PRETTY_NAME $(uname -m)"; dpkg -l openbox dbus | tail -2
bad=0; export bin
cat > case.sh <<'S'
if [ "$WM" = none ]; then sleep 1000 & w=$!; else
"$WM" & w=$!
for i in $(seq 50); do xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 0x && break; sleep 0.2; done
xprop -root _NET_SUPPORTING_WM_CHECK | grep 0x || { kill $w; exit 9; }
fi
"$bin" & t=$!
for i in $(seq 120); do kill -0 $t 2>/dev/null || break; sleep 0.5; done
if kill -0 $t 2>/dev/null; then echo HANG; sudo gdb -p $t -batch -ex 'thread apply all bt 25' 2>/dev/null | tail -120; kill -9 $t; fi
wait $t; r=$?; echo "PROGRAM rc $r"; kill $w; wait $w 2>/dev/null; exit $r
S
for wm in none openbox xfwm4; do for n in $(seq 4); do for bus in no yes; do
  pre=(); [ $bus = yes ] && pre=(dbus-run-session --)
  rc=0; WM=$wm timeout -k 5 100 xvfb-run -a -s "-screen 0 1280x1024x24" "${pre[@]}" bash case.sh > log 2>&1 || rc=$?
  echo "RESULT $VERSION_ID $wm #$n own-bus=$bus: rc $rc, $(grep -E 'PROGRAM|All tests' log | tr '\n' ' ')"
  [ $rc = 0 ] || { bad=1; grep -vE "GpuSurface|Warning" log | tail -150; ps -ef | grep -E "openbox|dbus|Xvfb|editor-formats" | grep -v grep; pkill Xvfb; pkill openbox; pkill dbus-daemon; }
done; done; done
exit $bad
