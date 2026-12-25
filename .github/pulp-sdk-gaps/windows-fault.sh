#!/bin/bash
# What the released Windows CLI's installer does, and what links and dialogs do.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd); V=${PULP_V:-1.308.0}; R=https://github.com/Generous-Corp/pulp/releases/download/v$V
say() { echo; echo "##### $*"; }
mkdir -p /c/w; cd /c/w
curl -fsSL $R/SHA256SUMS -o SHA256SUMS
for f in pulp-sdk-windows-x64.tar.gz pulp-windows-x64.zip; do curl -fsSL $R/$f -o $f; grep " $f\$" SHA256SUMS | sha256sum -c -; done
mkdir -p sdk cli; tar xzf pulp-sdk-windows-x64.tar.gz -C sdk; powershell -NoProfile -Command "Expand-Archive pulp-windows-x64.zip cli"
prefix=$(cygpath -m "$(dirname "$(find /c/w/sdk -path '*lib/cmake/Pulp' | head -1)" | sed 's,/lib/cmake$,,')")
pulp=$(find /c/w/cli -name pulp.exe | head -1); cpp=$(find /c/w/cli -name pulp-cpp.exe | head -1); echo "prefix $prefix cli $pulp $cpp"
command -v makensis || export PATH="/c/Program Files (x86)/NSIS:$PATH"; makensis //VERSION || { choco install nsis -y --no-progress | tail -2; makensis //VERSION; }
say "installer"
mkdir -p "ship/build/VST3/Gain Demo.vst3/Contents/x86_64-win" ship/build/CLAP
cp /c/Windows/System32/version.dll "ship/build/VST3/Gain Demo.vst3/Contents/x86_64-win/Gain Demo.vst3"; cp /c/Windows/System32/version.dll "ship/build/CLAP/Gain Demo.clap"
touch ship/build/CMakeCache.txt; printf 'cmake_minimum_required(VERSION 3.24)\nproject(Gain)\n' > ship/CMakeLists.txt; printf '[pulp]\nsdk_version = "%s"\n' $V > ship/pulp.toml
(cd ship && "$pulp" ship package --version 1.0.0; echo "exit $?"; ls -l artifacts)
setup=$(find ship/artifacts -name '*setup.exe' | head -1)
if [ -n "$setup" ]; then "$setup" //S; echo "installer exit $?"; sleep 5; fi
echo "found:"; find "/c/Program Files/Common Files" "/c/Program Files (x86)/Common Files" -iname 'Gain Demo*' 2>/dev/null
ls -d "/c/Program Files/Pulp" "/c/Program Files (x86)/Pulp" 2>&1
for v in 32 64; do echo "registry view $v:"; reg query 'HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\Gain Demo' //reg:$v 2>&1 | head -8; done
say "links and dialogs"
cmake -S "$here/probe" -B pb -DCMAKE_PREFIX_PATH="$prefix" > pb.log 2>&1 && cmake --build pb --config Release > pb2.log 2>&1 || tail -25 pb.log pb2.log
timeout 60 ./pb/Release/platform_probe.exe; echo "exit $?"
say "Vellum in the SDK"; grep -rlE 'Pulp::vellum|pulp-vellum' "$prefix/lib/cmake" | head -5; ls "$prefix/lib" | grep -i vellum; echo "(end of list)"
say "plug-ins from the SDK"
sed -n "/^mkdir -p proj\/src/,/^try()/p" "$here/linux-fault.sh" | sed '$d' > proj.sh; . ./proj.sh
cmake -S proj -B build -DCMAKE_PREFIX_PATH="$prefix" > cfg.log 2>&1 || { echo "CONFIGURE FAILED"; tail -25 cfg.log; }
for t in audio_app GainPlain_CLAP GainEditor_CLAP; do if cmake --build build --config Release --target $t > b.log 2>&1; then echo "$t: OK"; else echo "$t: FAILED"; grep -E 'error' b.log | sort -u | cut -c1-240 | head -8; fi; done
say "a plug-in that includes windows.h and uses std::max"
cp -R "$here/nominmax" nm; sed -i '/^#define NOMINMAX/d' nm/src/gain.cpp
nm() { rm -rf nb; cmake -S nm -B nb -DCMAKE_PREFIX_PATH="$prefix" "$@" > nb.log 2>&1 && cmake --build nb --config Release --target Gain_CLAP >> nb.log 2>&1 && echo OK || { echo FAILED; grep -E error nb.log | sort -u | head -4 | cut -c1-240; }; }
echo "as it is:"; nm; echo "with NOMINMAX set by hand:"; sed -i '/^add_compile_options/a add_compile_definitions(NOMINMAX)' nm/CMakeLists.txt; nm
say "pulp create"; mkdir -p c; cd c; git config --global user.name probe; git config --global user.email probe@example.invalid
(timeout 300 "$pulp" create vdemo --ui vellum --no-build; echo "create --ui vellum exit $?") 2>&1 | tail -15
(timeout 1800 "$pulp" create demo; echo "create exit $?") > create.log 2>&1; tail -40 create.log | cut -c1-240
exit 0
