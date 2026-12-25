#!/bin/bash
# The window tests and the native test on Windows, and a picture of the window
# with its menu bar. Run from a cl environment.
set -euo pipefail
mkdir -p shots; cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=ON \
  -DFETCHCONTENT_BASE_DIR="$PWD/fc" -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-test-standalone-contract-editor-sdl pulp-test-standalone-contract-editor-sdl-native -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|unresolved|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
window=$(find build -name pulp-test-standalone-contract-editor-sdl.exe -type f | head -1)
native=$(find build -name pulp-test-standalone-contract-editor-sdl-native.exe -type f | head -1)
bad=0
timeout 300 "$window" 2>&1 | tail -20 || bad=1
cat > ../shots.ps1 <<'P'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
# Only the test window's own rectangle is captured.
Add-Type @"
using System; using System.Runtime.InteropServices;
public struct R { public int Left, Top, Right, Bottom; }
public static class W {
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr FindWindowW(string c, string t);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out R r);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
"@
[void][W]::SetProcessDPIAware()
foreach ($i in 1..60) {
  Start-Sleep -Milliseconds 250
  $h = [W]::FindWindowW($null, "Child"); $r = New-Object R
  if ($h -eq [IntPtr]::Zero -or -not [W]::GetWindowRect($h, [ref]$r)) { continue }
  $w = $r.Right - $r.Left; $t = $r.Bottom - $r.Top
  if ($w -lt 100 -or $t -lt 100) { continue }
  $m = New-Object System.Drawing.Bitmap $w, $t
  $g = [System.Drawing.Graphics]::FromImage($m)
  $g.CopyFromScreen($r.Left, $r.Top, 0, 0, $m.Size)
  $m.Save("$($args[0])\win-{0:d2}.png" -f $i); $g.Dispose(); $m.Dispose()
}
P
powershell -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w ../shots.ps1)" "$(cygpath -w ../shots)" & p=$!
timeout 120 "$native" 2>&1 | grep -v '^\[pulp' | tail -40 || bad=1
wait $p || true
exit $bad
