# Where does a first install spend its time? Released files only.
$ErrorActionPreference = 'Continue'; $V = '1.309.0'; $R = "https://github.com/Generous-Corp/pulp/releases/download/v$V"
New-Item -ItemType Directory -Force C:\t | Out-Null; Set-Location C:\t
function T($label, $block) { $w = [Diagnostics.Stopwatch]::StartNew(); & $block | Out-Null; "{0,-60} {1,7:n1} s" -f $label, $w.Elapsed.TotalSeconds }
"real-time protection: $((Get-MpComputerStatus).RealTimeProtectionEnabled)  cores: $env:NUMBER_OF_PROCESSORS"
T 'CLI zip, Invoke-WebRequest with progress' { Invoke-WebRequest "$R/pulp-windows-x64.zip" -OutFile a.zip -UseBasicParsing }
T 'CLI zip, Invoke-WebRequest without progress' { $ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest "$R/pulp-windows-x64.zip" -OutFile b.zip -UseBasicParsing }
T 'Expand-Archive' { Expand-Archive a.zip x1 }
T 'SDK, curl' { curl.exe -fsSL -o sdk.tgz "$R/pulp-sdk-windows-x64.tar.gz" }
T 'SDK, SHA-256' { Get-FileHash sdk.tgz }
New-Item -ItemType Directory s1, s2 | Out-Null
T 'SDK, tar -xzf on C:' { tar.exe -xzf sdk.tgz -C s1 }
"files: $((Get-ChildItem s1 -Recurse -File).Count)  bytes: $((Get-ChildItem s1 -Recurse -File | Measure-Object Length -Sum).Sum)"
T 'copy the tree' { Copy-Item s1 s3 -Recurse }
T 'delete the copy' { Remove-Item s3 -Recurse -Force }
foreach ($mp in '', '/MP') {
  New-Item -ItemType Directory "c$mp".Replace('/','') -Force | Out-Null
  @"
cmake_minimum_required(VERSION 3.24)
project(c CXX)
include(FetchContent)
FetchContent_Declare(Catch2 URL https://github.com/catchorg/Catch2/archive/refs/tags/v3.16.1.tar.gz URL_HASH SHA256=d16bd1b8b2364918bd472cb216394acb93bde6784890df0d91bccfb3f28d777d DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
FetchContent_MakeAvailable(Catch2)
if("$mp" STREQUAL "/MP")
  target_compile_options(Catch2 PRIVATE /MP)
endif()
"@ | Set-Content "c$($mp.Replace('/',''))\CMakeLists.txt"
  $d = "c$($mp.Replace('/',''))"; cmake -S $d -B "$d\b" | Out-Null
  T "Catch2 Release '$mp'" { cmake --build "$d\b" --config Release --parallel }
  Get-ChildItem "$d\b" -Recurse -Filter Catch2.lib | ForEach-Object { "$($_.Name) $($_.Length)" }
}
exit 0
