#!/bin/bash
# run.sh baseline|lost|kept: the built app on a virtual screen with a real accessibility bus.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); cd "$RUNNER_TEMP"
exe=$(find "$RUNNER_TEMP/app" -type f -name 'Cursor App*' -perm -u+x ! -name '*.*' | head -1); test -n "$exe"
export PULP_AUDIO_DEVICE=null VK_DRIVER_FILES
VK_DRIVER_FILES=$(find /usr/share/vulkan -name 'lvp_icd*.json' | head -1)
# With CI set the app is a screenshot tool and opens no window.
for n in 1 2; do echo "=== run $n"
  env -u CI xvfb-run -a -s "-screen 0 1280x1024x24 -noreset" dbus-run-session -- \
    timeout 600 /usr/bin/python3 "$here/check.py" "$exe" "$RUNNER_TEMP/probe" "$1"; done
