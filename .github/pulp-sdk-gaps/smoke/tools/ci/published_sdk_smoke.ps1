# published_sdk_smoke.ps1
#
# Runs every ```powershell block of docs/guides/platforms/windows-sdk.md in
# order, in one session, with the published CLI and SDK. The page is the test:
# a step it leaves out fails here.
#
# A hosted runner has far more installed than a new user's machine, so PATH is
# cut down to Windows itself and the tools the page names. Git for Windows brings
# git-lfs with it, so this cannot show that Pulp works without git-lfs.
#
# PULP_SMOKE_CLI and PULP_SMOKE_SDK, the paths of two release archives, test a
# release that is not published yet: they replace the page's install line.
#
# It installs Pulp and the plug-ins, so it runs only on a GitHub-hosted runner.
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or -not $env:RUNNER_TEMP) {
    Write-Host 'error: this test installs software; it runs only on a GitHub-hosted runner'; exit 1
}
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$page = Join-Path $root 'docs\guides\platforms\windows-sdk.md'

$tools = [ordered]@{
    'Git.Git'       = "$env:ProgramFiles\Git\cmd\git.exe"
    'Kitware.CMake' = "$env:ProgramFiles\CMake\bin\cmake.exe"
    'NSIS.NSIS'     = "${env:ProgramFiles(x86)}\NSIS\makensis.exe"
}
$text = Get-Content -Raw $page
foreach ($id in $tools.Keys) {
    if ($text -notmatch [regex]::Escape($id)) { Write-Error "the page no longer names $id"; exit 1 }
    if (-not (Test-Path $tools[$id])) { Write-Error "$id is not installed at $($tools[$id])"; exit 1 }
}
$env:Path = @("$env:SystemRoot\System32", $env:SystemRoot, "$env:SystemRoot\System32\WindowsPowerShell\v1.0",
              "$env:ProgramFiles\Git\cmd", "$env:ProgramFiles\CMake\bin") -join ';'
foreach ($hidden in 'python', 'ninja', 'cl', 'makensis') {
    if (Get-Command $hidden -ErrorAction SilentlyContinue) { Write-Error "$hidden is still on PATH"; exit 1 }
}
& "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -property displayName
$env:GIT_CONFIG_GLOBAL = Join-Path $env:RUNNER_TEMP 'published-sdk-gitconfig'
git config --global user.name 'Pulp smoke'
git config --global user.email 'smoke@example.invalid'

$work = Join-Path $env:RUNNER_TEMP 'published-sdk'
New-Item -ItemType Directory -Force $work | Out-Null
Set-Location $work

function Install-Candidate {
    $pulp = Join-Path $env:USERPROFILE '.pulp'
    Expand-Archive $env:PULP_SMOKE_CLI (Join-Path $pulp 'bin') -Force
    & "$env:SystemRoot\System32\tar.exe" -xzf $env:PULP_SMOKE_SDK -C $work
    if ($LASTEXITCODE -ne 0) { throw 'the SDK archive does not unpack' }
    $version = (Get-Content (Join-Path $work 'pulp-sdk\version.txt')).Trim()
    New-Item -ItemType Directory -Force (Join-Path $pulp 'sdk') | Out-Null
    Move-Item (Join-Path $work 'pulp-sdk') (Join-Path $pulp "sdk\$version")
    $env:Path = "$(Join-Path $pulp 'bin');$env:Path"
}

$blocks = [regex]::Matches($text, '(?ms)^```powershell\r?\n(.*?)^```')
if ($blocks.Count -lt 3) { Write-Error "found only $($blocks.Count) command blocks in the page"; exit 1 }
foreach ($block in $blocks) {
    foreach ($line in ($block.Groups[1].Value -split '\r?\n' | Where-Object { $_.Trim() })) {
        if ($env:PULP_SMOKE_SDK -and $line -match 'install\.ps1') { $line = 'Install-Candidate' }
        Write-Host "PS> $line"
        $global:LASTEXITCODE = 0
        # Windows PowerShell turns a native program's stderr into errors when it
        # is redirected, so nothing is: only the exit code counts.
        try { Invoke-Expression $line } catch { Write-Host "error: $_"; exit 1 }
        if ($LASTEXITCODE -ne 0) { Write-Host "error: exit code $LASTEXITCODE from: $line"; exit 1 }
    }
}

$plugins = Get-ChildItem build\VST3, build\CLAP -Recurse -Include *.vst3, *.clap -ErrorAction SilentlyContinue
if (-not $plugins) { Write-Error 'no plug-in in build\VST3 or build\CLAP'; exit 1 }
$plugins | ForEach-Object { $_.FullName }
# Visual Studio makes an empty Debug folder for every target, so only a plug-in in
# one counts.
$debug = Get-ChildItem build-ship -Recurse -File -Include *.dll, *.vst3, *.clap |
    Where-Object { $_.DirectoryName -match '\\Debug(\\|$)' }
if ($debug) {
    Write-Error "pulp ship built a Debug plug-in: $($debug.FullName -join ', ')"; exit 1
}
$setup = Get-ChildItem artifacts -Filter *.exe | Select-Object -First 1
if (-not $setup) { Write-Error 'no installer in artifacts'; exit 1 }

Write-Host "== install $($setup.Name)"
$run = Start-Process $setup.FullName -ArgumentList '/S' -Wait -PassThru
if ($run.ExitCode -ne 0) { Write-Error "the installer ended with $($run.ExitCode)"; exit 1 }
foreach ($kind in 'VST3', 'CLAP') {
    $folder = Join-Path $env:CommonProgramFiles $kind
    if (-not (Get-ChildItem $folder -Recurse -Filter "*.$($kind.ToLower())" -ErrorAction SilentlyContinue)) {
        Write-Error "the installer put no $kind plug-in in $folder"; exit 1
    }
}
# A .clap has no bundle for its runtime files, and stops its host without them.
$records = Get-ChildItem build-ship\CLAP -Filter *.pulp-build-info.json -ErrorAction SilentlyContinue
if (-not $records) { Write-Error 'no build record in build-ship\CLAP'; exit 1 }
foreach ($record in $records) {
    $clap = $record.Name -replace '\.pulp-build-info\.json$', '.clap'
    $installed = Get-ChildItem "$env:CommonProgramFiles\CLAP" -Recurse -Filter $clap | Select-Object -First 1
    if (-not $installed) { Write-Error "the installer left out $clap"; exit 1 }
    foreach ($library in (Get-Content $record.FullName -Raw | ConvertFrom-Json).bundled_runtime_libraries) {
        if (-not (Test-Path (Join-Path $installed.DirectoryName $library.file))) {
            Write-Error "the installer left $($library.file) out from beside $clap"; exit 1
        }
    }
}
Write-Host 'OK: the page works on a clean Windows machine.'
exit 0
