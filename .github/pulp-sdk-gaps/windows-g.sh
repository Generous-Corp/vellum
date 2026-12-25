#!/bin/bash
# How long does a first `pulp create` take, released and patched?
set -uo pipefail
R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; mkdir -p cli; curl -fsSL $R/pulp-windows-x64.zip -o cli.zip; /c/Windows/System32/tar.exe -xf cli.zip -C cli
cd pulp; cmake -S . -B build -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
for t in pulp-test-cli-fetchcontent-cache pulp-windows-std-exceptions pulp-cli; do cmake --build build --config Release --parallel 4 --target $t > ../build.log 2>&1 && echo "built $t" || { echo "FAILED $t"; grep -E "error C|error LNK|fatal" ../build.log | head -20; exit 1; }; done
"$(find build -name pulp-test-cli-fetchcontent-cache.exe | head -1)" | tail -3
new=$(cygpath -w "$(find "$PWD/build" -name pulp-cpp.exe | head -1)"); old=$(cygpath -w "$(find "$PWD/../cli" -name pulp-cpp.exe | head -1)"); cd ..
# Outside the checkout: a CLI inside one builds Pulp from source.
mkdir -p /c/new; cp "$(cygpath -u "$new")" /c/new/pulp-cpp.exe; new='C:\new\pulp-cpp.exe'; which tar
git config --global user.name probe; git config --global user.email probe@example.invalid
cat > t.ps1 <<'PS'
param($exe, $dir)
New-Item -ItemType Directory $dir -Force | Out-Null; Set-Location $dir
Remove-Item "$env:USERPROFILE\.pulp" -Recurse -Force -ErrorAction SilentlyContinue
foreach ($a in @(@('create', 'demo', '--no-build'), @('create', 'demo2'))) {
  $w = [Diagnostics.Stopwatch]::StartNew(); cmd /c "$exe $($a -join ' ') > log.txt 2>&1"; "{0}: exit {1} after {2:n0} s" -f ($a -join ' '), $LASTEXITCODE, $w.Elapsed.TotalSeconds; Get-Content log.txt -Tail 12 }
cmd /c "$exe create v --ui vellum --no-build > log.txt 2>&1"; "vellum: exit $LASTEXITCODE"; Get-Content log.txt -Tail 1
PS
for v in new old; do echo "=== $v"; [ $v = new ] || export PATH="/c/Windows/System32:$PATH"; powershell -NoProfile -ExecutionPolicy Bypass -File t.ps1 "${!v}" "C:\\g-$v"; done
grep -c MP cli/x 2>/dev/null; exit 0
