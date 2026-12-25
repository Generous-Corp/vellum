#!/bin/bash
# The fixed installer, dialogs and links on Windows. Run from a cl environment.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); V=1.308.0; R=https://github.com/Generous-Corp/pulp/releases/download/v$V
say() { echo; echo "##### $*"; }
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=ON \
  -DFETCHCONTENT_BASE_DIR="$PWD/fc" -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
b() { cmake --build build --parallel 4 --target "$@" -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|unresolved|ninja:" ../build.log | cut -c1-400 | head -40; return 1; }; }
b pulp-test-windows-native-dialogs pulp-test-platform-dialog-delivery pulp-test-platform-win32-main-thread pulp-test-group-core-platform pulp-test-nsis-installer
exe() { find build -name "$1.exe" -type f | head -1; }
bad=0
export PULP_TEST_NATIVE_DIALOGS=1
no_redefinition() { if grep -n "C4005" ../build*.log | grep -i NOMINMAX | head -5 | grep .; then echo "NOMINMAX is redefined"; bad=1; else echo "no NOMINMAX redefinition warning"; fi; }
no_redefinition
say "native dialogs"
dialogs=$(exe pulp-test-windows-native-dialogs)
one() { # one case by itself, so a hang names its test and shows its threads
  echo "--- $1"; "$dialogs" "$1" -r compact -s > ../one.log 2>&1 & local p=$! i rc=0
  for i in $(seq 75); do kill -0 $p 2>/dev/null || break; sleep 1; done
  if kill -0 $p 2>/dev/null; then
    local w; w=$(cat /proc/$p/winpid); echo "HANGS after 75 s (process $w)"; bad=1
    timeout 240 powershell -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w "$here/hang.ps1")" "$w" || true
    taskkill //F //PID "$w" || true
  fi
  wait $p || rc=$?; echo "exit $rc"; [ $rc = 0 ] || bad=1
  tail -40 ../one.log | cut -c1-300
}
one "the wait for a dialog's thread*"
one "open_async shows*"
one "a dialog cancelled before*"
one "destroying the scope closes the save*"
one "a chosen file name*"
one "destroying the scope also*"
for n in pulp-test-platform-dialog-delivery pulp-test-platform-win32-main-thread pulp-test-group-core-platform pulp-test-nsis-installer; do say $n; a=(); [ $n != pulp-test-group-core-platform ] || a=("[file-dialog]"); timeout 180 "$(exe $n)" ${a[@]+"${a[@]}"} > ../t.log 2>&1 || { echo "FAILED"; bad=1; }; tail -25 ../t.log; done
b pulp-cli
no_redefinition
say "installer: an old x86 install first, then the new one over it"
command -v makensis || export PATH="/c/Program Files (x86)/NSIS:$PATH"; makensis //VERSION || { choco install nsis -y --no-progress | tail -2; makensis //VERSION; }
w=/c/w; mkdir -p $w/cli "$w/ship/build/VST3/Gain Demo.vst3/Contents/x86_64-win" $w/ship/build/CLAP
curl -fsSL $R/SHA256SUMS -o $w/SHA256SUMS; curl -fsSL $R/pulp-windows-x64.zip -o $w/pulp-windows-x64.zip
(cd $w && grep ' pulp-windows-x64.zip$' SHA256SUMS | sha256sum -c -; powershell -NoProfile -Command "Expand-Archive pulp-windows-x64.zip cli")
cp /c/Windows/System32/version.dll "$w/ship/build/VST3/Gain Demo.vst3/Contents/x86_64-win/Gain Demo.vst3"; cp /c/Windows/System32/version.dll "$w/ship/build/CLAP/Gain Demo.clap"
touch $w/ship/build/CMakeCache.txt; printf 'cmake_minimum_required(VERSION 3.24)\nproject(Gain)\n' > $w/ship/CMakeLists.txt; printf '[pulp]\nsdk_version = "%s"\n' $V > $w/ship/pulp.toml
state() { find "/c/Program Files/Common Files" "/c/Program Files (x86)/Common Files" -iname 'Gain Demo*' 2>/dev/null || true
  for v in 32 64; do echo "registry view $v:"; reg query 'HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\Gain Demo' //reg:$v 2>&1 | head -8 || true; done; }
new=$PWD/$(exe pulp-cpp); old=$(find $w/cli -name pulp-cpp.exe | head -1)
(cd $w/ship && "$old" ship package --version 0.9.0); "$w/ship/artifacts/Gain Demo-0.9.0-setup.exe" //S; sleep 5; echo "--- after the released installer"; state
(cd $w/ship && "$new" ship package --version 1.0.0); "$w/ship/artifacts/Gain Demo-1.0.0-setup.exe" //S; sleep 5; echo "--- after the new installer"; state
C="/c/Program Files/Common Files"; X="/c/Program Files (x86)/Common Files"
ok() { if "$@"; then echo "ok: $*"; else echo "NOT: $*"; bad=1; fi; }
ok test -f "$C/VST3/Gain Demo.vst3/Contents/x86_64-win/Gain Demo.vst3"; ok test -e "$C/CLAP/Gain Demo.clap"
ok test ! -e "$X/VST3/Gain Demo.vst3"; ok test ! -e "$X/CLAP/Gain Demo.clap"
key='HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\Gain Demo'
ok reg query "$key" //reg:64 > /dev/null; if reg query "$key" //reg:32 > /dev/null 2>&1; then echo "NOT: the 32-bit entry is gone"; bad=1; fi
un=$(reg query "$key" //v UninstallString //reg:64 | grep -oE '[A-Z]:.*\.exe' | head -1); echo "uninstaller: $un"
ok test -f "$(cygpath -u "$un")"
"$(cygpath -u "$un")" //S; sleep 8; echo "--- after uninstall"; state
ok test ! -e "$C/VST3/Gain Demo.vst3"; ok test ! -e "$C/CLAP/Gain Demo.clap"
if reg query "$key" //reg:64 > /dev/null 2>&1; then echo "NOT: the entry is gone"; bad=1; fi
control() { # name file old new test: that test must hang or fail without the line
  say "control: $1"
  python - "$2" "$3" "$4" <<'P'
import sys
p,a,b=sys.argv[1:]; s=open(p,newline='').read()
assert s.count(a)==1,a; open(p,'w',newline='').write(s.replace(a,b))
P
  b pulp-test-windows-native-dialogs
  rc=0; timeout 60 "$(exe pulp-test-windows-native-dialogs)" "$5" -r compact -s > ../c.log 2>&1 || rc=$?; tail -5 ../c.log | cut -c1-250; echo "exit $rc (124 is a hang)"
  [ $rc != 0 ] || { echo "control passed: the test cannot fail"; bad=1; }
  git checkout -q -- core
}
worker=core/platform/src/dialog_worker.hpp
control "sent messages are not answered" $worker "WAIT_OBJECT_0 + 1)" "WAIT_OBJECT_0 + 99)" "destroying the scope closes the save*"
control "COM calls are not answered" $worker "if (apartment &&" "if (false && apartment &&" "the wait for a dialog's thread*"
control "IFileDialog::Close instead of Cancel" core/platform/platform/win/file_dialog_win.cpp "PostMessageW(own, WM_COMMAND, IDCANCEL, 0);" "t_dialog->Close(HRESULT_FROM_WIN32(ERROR_CANCELLED));" "open_async shows*"
say "SDK consumer"
cmake --build build --parallel 4 --target pulp-sdk-install-dependencies -- -k 0 > ../build2.log 2>&1 || { grep -nE "error|FAILED|unresolved|ninja:" ../build2.log | cut -c1-400 | head -40; exit 1; }
no_redefinition
cmake --install build --prefix C:/w/sdk > ../install.log 2>&1 || { tail -40 ../install.log; exit 1; }
cp -R "$here/probe" $w/probe; cp -R "$here/nominmax" $w/nominmax; cd $w
cmake -S probe -B pb -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH=C:/w/sdk -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl > pb.log 2>&1 && cmake --build pb >> pb.log 2>&1 || { tail -25 pb.log; exit 1; }
timeout 60 ./pb/platform_probe.exe | tee probe.txt || echo "probe exit $?"
ok grep -q "open_url: opened" probe.txt; ok grep -q "a dialog window appeared: yes" probe.txt
cmake -S nominmax -B nb -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH=C:/w/sdk -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl > nb.log 2>&1 && cmake --build nb --target Gain_CLAP >> nb.log 2>&1 && echo "a plug-in that includes windows.h: OK" || { grep -E "error" nb.log | head; tail -15 nb.log; bad=1; }
exit $bad
