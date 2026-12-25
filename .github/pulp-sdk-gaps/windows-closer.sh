#!/bin/bash
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd); mkdir -p /c/w; cd /c/w
cmake -S "$here/closer" -B cb > cb.log 2>&1 && cmake --build cb --config Release >> cb.log 2>&1 || { tail -30 cb.log; exit 1; }
for m in close wmclose idcancel close+idcancel; do for w in open save replace; do echo; timeout 90 ./cb/Release/closer.exe $m $w; echo "exit $?"; done; done
exit 0
