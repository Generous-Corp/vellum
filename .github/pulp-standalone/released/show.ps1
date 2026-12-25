# Usage: show.ps1 APP SHOTS NAME
param([string]$App, [string]$Out, [string]$Name)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$tag = $Name -replace ' ', '-'; $log = "$Out\$tag.log"; $err = "$Out\$tag.err"
function Shot($file) {
  $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
  $i = New-Object System.Drawing.Bitmap $b.Width, $b.Height
  [System.Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); $i.Save($file)
}
$p = Start-Process -FilePath $App -PassThru -RedirectStandardOutput $log -RedirectStandardError $err
$null = $p.Handle
for ($i = 0; $i -lt 30 -and -not $p.HasExited; $i++) { Start-Sleep 1; $p.Refresh(); if (-not $p.HasExited -and $p.MainWindowHandle -ne 0) { break } }
Write-Output "=== $Name on Windows"
if (-not $p.HasExited -and $p.MainWindowHandle -ne 0) {
  Start-Sleep 5; $p.Refresh()
  Write-Output "show: window '$($p.MainWindowTitle)', running $(-not $p.HasExited)"
  $null = (New-Object -ComObject WScript.Shell).AppActivate($p.Id); Start-Sleep 1; Shot "$Out\$tag-1-open.png"
  [System.Windows.Forms.SendKeys]::SendWait('^,'); Start-Sleep 3; Shot "$Out\$tag-2-after-ctrl-comma.png"
  $null = $p.CloseMainWindow(); $null = $p.WaitForExit(10000)
} else { Write-Output 'show: NO WINDOW'; Shot "$Out\$tag-1-open.png" }
if (-not $p.HasExited) { Write-Output 'show: still running, stopped by the script'; $p.Kill() }
$p.WaitForExit(); Write-Output "show: exit $($p.ExitCode)"; Write-Output '--- its output'
Get-Content $log, $err -Tail 40
exit 0
