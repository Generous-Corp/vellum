# Open the app with a real Vellum editor, see that it stays up, close it.
param([string]$App, [string]$Work)
$ErrorActionPreference = 'Stop'
$env:PULP_AUDIO_DEVICE = 'null'
Remove-Item Env:CI -ErrorAction SilentlyContinue
$out = "$Work\vellum-app.log"; $err = "$Work\vellum-app.err"
$p = Start-Process -FilePath $App -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
$null = $p.Handle
for ($i = 0; $i -lt 60 -and -not $p.HasExited; $i++) { Start-Sleep 1; $p.Refresh(); if ($p.MainWindowHandle -ne 0) { break } }
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Win { [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr w, uint c); }
"@
$child = [IntPtr]::Zero
if (-not $p.HasExited) { Start-Sleep 8; $p.Refresh(); $child = [Win]::GetWindow($p.MainWindowHandle, 5) }
Write-Output "drive: window '$($p.MainWindowTitle)' child $child exited $($p.HasExited)"
$up = -not $p.HasExited -and $child -ne [IntPtr]::Zero
if (-not $p.HasExited) { $null = $p.CloseMainWindow(); if (-not $p.WaitForExit(20000)) { Write-Output 'drive: did not close'; $up = $false; $p.Kill(); $p.WaitForExit() } }
Write-Output "drive: exit $($p.ExitCode)"
Get-Content $out, $err -Tail 40
if (-not $up -or $p.ExitCode -ne 0) { exit 1 }
