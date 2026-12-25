# `pulp create`, build and package the way a user would, from plain PowerShell.
$ErrorActionPreference = 'Continue'; $V = '1.309.0'; $R = "https://github.com/Generous-Corp/pulp/releases/download/v$V"
New-Item -ItemType Directory -Force C:\u | Out-Null; Set-Location C:\u
curl.exe -fsSL "$R/SHA256SUMS" -o SHA256SUMS; curl.exe -fsSL "$R/pulp-windows-x64.zip" -o pulp-windows-x64.zip
$want = ((Select-String -Path SHA256SUMS -Pattern 'pulp-windows-x64.zip$').Line -split '\s+')[0]
if ((Get-FileHash pulp-windows-x64.zip).Hash -ne $want) { throw 'wrong checksum' }
Expand-Archive pulp-windows-x64.zip cli; $pulp = (Get-ChildItem cli -Recurse -Filter pulp.exe | Select-Object -First 1).FullName
git config --global user.name probe; git config --global user.email probe@example.invalid
"tar: $((Get-Command tar.exe).Source)"; "makensis: $((Get-Command makensis.exe -ErrorAction SilentlyContinue).Source)"
function Run($label, $list, $tail) { "##### $label"; $t = Get-Date; cmd /c "$pulp $($list -join ' ') > out.txt 2>&1"; "exit $LASTEXITCODE after $([int]((Get-Date) - $t).TotalSeconds) s"; Get-Content out.txt -Tail $tail | ForEach-Object { $_.Substring(0, [Math]::Min(240, $_.Length)) } }
Run 'pulp create' @('create', 'demo') 45
Run 'pulp create --ui vellum' @('create', 'vdemo', '--ui', 'vellum', '--no-build') 8
if (Test-Path demo) { Set-Location demo; Run 'pulp build' @('build') 8; Run 'pulp ship package' @('ship', 'package', '--version', '1.0.0') 8; Get-ChildItem artifacts -ErrorAction SilentlyContinue | Format-Table Name, Length }
exit 0
