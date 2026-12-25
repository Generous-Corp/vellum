#!/bin/bash
# What a released Pulp standalone shows: a UI package's editor, and Pulp's own.
# Records what happens and judges nothing: a missing window is a finding.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); tag=v1.309.0
if [ "$RUNNER_OS" = Windows ]; then
  file=pulp-sdk-windows-x64.tar.gz sum=7e8f33cc463ed90044feb2d348599c696b43774e108596166eec3c62a92a36ca
else file=pulp-sdk-linux-x64.tar.gz sum=03ba56f46e7ee9a46b273dc9964e8a92a08595e11a077989cbb639075e80db98; fi
mkdir released && cd released; work=$PWD; [ "$RUNNER_OS" = Windows ] && work=$(cygpath -m "$work")
curl -fsSL --retry 5 -o "$file" "https://github.com/Generous-Corp/pulp/releases/download/$tag/$file"
echo "$sum  $file" | sha256sum -c -
mkdir sdk shots; tar -xzf "$file" -C sdk
config=$(find sdk -name PulpConfig.cmake | head -1); echo "released SDK: $tag, $config"
cc=(); [ "$RUNNER_OS" = Windows ] && cc=(-DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl)
cp -R "$here" src
cmake -S src -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPulp_DIR="$work/$(dirname "$config")" ${cc[@]+"${cc[@]}"} 2>&1 | tail -30
cmake --build build --parallel 4 2>&1 | tail -30 | cut -c1-500
export PULP_AUDIO_DEVICE=null
unset CI # with it set, the app is a screenshot tool and opens no window
if [ "$RUNNER_OS" = Windows ]; then
  for name in "Package App" "Own App"; do
    app=$(find build -type f -name "$name*.exe" | head -1); [ -n "$app" ] || { find build -name '*.exe'; exit 1; }
    powershell -NoProfile -ExecutionPolicy Bypass -File "$here/show.ps1" "$(cygpath -w "$PWD/$app")" "$(cygpath -w "$PWD/shots")" "$name"
  done
else
  for name in "Package App" "Own App"; do
    app=$(find build -type f -name "$name" -perm -u+x | head -1); [ -n "$app" ] || { find build -type f -perm -u+x; exit 1; }
    xvfb-run -a -s "-screen 0 1280x1024x24 -noreset" dbus-run-session -- "$here/show.sh" "$PWD/$app" "$PWD/shots" "$name"
  done
fi
