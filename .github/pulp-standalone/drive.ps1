# Drive an app with a real Vellum editor. Usage: drive.ps1 APP WORK wheel|again|text (again: what the saved state looks like)
param([string]$App, [string]$Work, [string]$What)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Win {
  public struct Rect { public int L, T, R, B; }
  public struct Pt { public int X, Y; }
  [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr w, uint c);
  [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr w, out Rect r);
  [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr w, ref Pt p);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr w, IntPtr after, int x, int y, int cx, int cy, uint f);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr w, out Rect r);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint x, uint y, int d, UIntPtr e);
}
"@
$env:PULP_AUDIO_DEVICE = 'null'
Remove-Item Env:CI -ErrorAction SilentlyContinue
$shots = "$Work\shots"; $null = New-Item -ItemType Directory -Force $shots
$out = "$shots\$What.log"; $err = "$shots\$What.err"
$p = Start-Process -FilePath $App -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
$null = $p.Handle
for ($i = 0; $i -lt 60 -and -not $p.HasExited; $i++) { Start-Sleep 1; $p.Refresh(); if (-not $p.HasExited -and $p.MainWindowHandle -ne 0) { break } }
if ($p.HasExited) { Write-Output "drive: $What exited early with $($p.ExitCode)"; Get-Content $out, $err -Tail 40; exit 1 }
Start-Sleep 8; $p.Refresh(); $w = $p.MainWindowHandle; $child = [Win]::GetWindow($w, 5)
Write-Output "drive: window '$($p.MainWindowTitle)' child $child exited $($p.HasExited)"
$null = (New-Object -ComObject WScript.Shell).AppActivate($p.Id); Start-Sleep 1
$r = New-Object Win+Rect; $null = [Win]::GetClientRect($w, [ref]$r); $o = New-Object Win+Pt; $null = [Win]::ClientToScreen($w, [ref]$o)
function At($fx, $fy) { $null = [Win]::SetCursorPos($o.X + [int]($r.R * $fx), $o.Y + [int]($r.B * $fy)); Start-Sleep -Milliseconds 400 }
function Shot($name) {
  $i = New-Object System.Drawing.Bitmap $r.R, $r.B
  [System.Drawing.Graphics]::FromImage($i).CopyFromScreen($o.X, $o.Y, 0, 0, $i.Size); $i.Save("$shots\$What-$name.png")
  Write-Output "shot $What-$name $((Get-FileHash "$shots\$What-$name.png").Hash.Substring(0, 12)) $($r.R)x$($r.B)"
}
$good = $child -ne [IntPtr]::Zero
if ($What -eq 'wheel') {
  Shot '1-open'
  At 0.5 0.5; for ($i = 0; $i -lt 20; $i++) { [Win]::mouse_event(0x0800, 0, 0, 120, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60 }
  Start-Sleep 1; Shot '2-up'
  At 0.5 0.5; [Win]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
  for ($i = 1; $i -le 12; $i++) { $null = [Win]::SetCursorPos($o.X + [int]($r.R / 2), $o.Y + [int]($r.B / 2) - 5 * $i); Start-Sleep -Milliseconds 50 }
  [Win]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep 1; Shot '3-drag'
  $f = New-Object Win+Rect; $null = [Win]::GetWindowRect($w, [ref]$f)
  $null = [Win]::SetWindowPos($w, [IntPtr]::Zero, 0, 0, ($f.R - $f.L) + [int]($r.R / 2), ($f.B - $f.T) + [int]($r.B / 2), 0x0016)
  Start-Sleep 2; $null = [Win]::GetClientRect($w, [ref]$r); $c = New-Object Win+Rect; $null = [Win]::GetClientRect($child, [ref]$c)
  Write-Output "drive: resized, window $($r.R)x$($r.B), editor $($c.R)x$($c.B)"; if ($r.R -ne $c.R -or $r.B -ne $c.B) { $good = $false }
  Shot '4-larger'
} elseif ($What -eq 'again') { Shot '1-reopened' } else {
  At 0.33 0.5; [Win]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero); [Win]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep 1
  [System.Windows.Forms.SendKeys]::SendWait('Hi a,b 12x'); [System.Windows.Forms.SendKeys]::SendWait('{BACKSPACE}'); Start-Sleep 1; Shot '1-typed'
}
if ($p.HasExited) { $good = $false } else {
  $null = $p.CloseMainWindow(); if (-not $p.WaitForExit(20000)) { Write-Output 'drive: did not close'; $good = $false; $p.Kill() }
}
$p.WaitForExit(); Write-Output "drive: $What exit $($p.ExitCode)"; Get-Content $out, $err -Tail 40
if ($What -ne 'text') {
  # The knob starts at 0.25: the wheel and the drag must move it, and the next start must show the same value.
  $value = (Get-Content $out | Where-Object { $_ -match 'value ([0-9.]+)' } | Select-Object -Last 1) -replace '.*value ([0-9.]+).*', '$1'
  if ($What -eq 'wheel') { Set-Content "$shots\value.txt" $value; if (-not $value -or $value -eq '0.2500') { Write-Output 'drive: the value did not move'; $good = $false } }
  elseif ($value -ne (Get-Content "$shots\value.txt")) { Write-Output 'drive: the value was not restored'; $good = $false }
}
if ($What -eq 'text') {
  $last = Get-Content $out | Where-Object { $_ -match '^text field:' } | Select-Object -Last 1
  Write-Output "drive: last $last"; if ($last -ne 'text field: [Hi a,b 12]') { $good = $false }
}
if (-not $good -or $p.ExitCode -ne 0) { exit 1 }
