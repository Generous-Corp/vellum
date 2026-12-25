# Installs the built installer silently, starts the program from where it was
# installed, uninstalls, and lists whatever is left.
param([string]$Publisher)
$ErrorActionPreference = 'Stop'
$setup = Get-ChildItem artifacts -Filter *-setup.exe | Select-Object -First 1
"##### install ($Publisher publisher): $($setup.Name)"
$before = @(Get-ChildItem $env:ProgramFiles -Directory | ForEach-Object Name)
$p = Start-Process $setup.FullName -ArgumentList '/S' -Wait -PassThru
if ($p.ExitCode -ne 0) { throw "the installer exited $($p.ExitCode)" }
$added = @(Get-ChildItem $env:ProgramFiles -Directory | Where-Object { $before -notcontains $_.Name })
"new folders under Program Files: $($added.Name -join ', ')"
if ($added.Count -ne 1) { throw 'expected one publisher folder' }
Get-ChildItem $added[0].FullName -Recurse | ForEach-Object FullName
$app = Get-ChildItem $added[0].FullName -Recurse -File -Filter *.exe |
  Where-Object Name -ne 'uninstall.exe' | Select-Object -First 1
if (-not $app) { throw 'no program was installed' }
$run = Start-Process $app.FullName -PassThru -RedirectStandardOutput run.out -RedirectStandardError run.err
Start-Sleep -Seconds 10
if ($run.HasExited) { "the program exited $($run.ExitCode)" } else { 'the program is running'; $run.Kill(); $run.WaitForExit() }
Get-Content run.out, run.err | Select-Object -First 20
if (-not (Select-String -Quiet -Pattern 'PulpGain Standalone' run.out, run.err)) { throw 'the program did not start' }
$u = Get-ChildItem $added[0].FullName -Recurse -Filter uninstall.exe | Select-Object -First 1
Start-Process $u.FullName -ArgumentList '/S' -Wait
Start-Sleep -Seconds 15
$left = @()
if (Test-Path $added[0].FullName) { $left += Get-ChildItem $added[0].FullName -Recurse | ForEach-Object FullName; $left += $added[0].FullName }
$left += Get-ChildItem "$env:ProgramData" -Recurse -Filter preset.txt -ErrorAction SilentlyContinue | ForEach-Object FullName
$left += Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall' | Where-Object PSChildName -eq 'PulpGain' | ForEach-Object Name
if ($left) { "LEFT BEHIND:"; $left; exit 1 }
'uninstall left nothing'
