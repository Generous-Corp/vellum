#!/bin/bash
# The packaging tests, then `pulp ship package` on the gain example built with a
# manufacturer of its own, and a listing of what the package holds.
set -euo pipefail
cd pulp
windows=; case "$(uname -s)" in MINGW*|MSYS*) windows=1;; esac
sed -i 's/MANUFACTURER    "Pulp"/MANUFACTURER    "Proof Audio Co"/' examples/pulp-gain/CMakeLists.txt
grep -q 'Proof Audio Co' examples/pulp-gain/CMakeLists.txt
cc=(); [ -z "$windows" ] || cc=(-DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl)
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_DEV_BUILD=OFF -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=ON -DPULP_ENABLE_GPU=ON \
  -DFETCHCONTENT_BASE_DIR="$PWD/fc" "${cc[@]}" > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-cli PulpGain_VST3 PulpGain_CLAP PulpGain_Standalone \
  pulp-test-nsis-installer pulp-test-cli-ship-shellout -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|unresolved|undefined|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
bad=0
cli=$(find "$PWD/build/tools/cli" -maxdepth 2 -type f \( -name pulp -o -name pulp-cpp -o -name pulp.exe -o -name pulp-cpp.exe \) | head -1)
export PULP_CLI_PATH="$cli"
for t in nsis-installer cli-ship-shellout; do
  exe=$(find build -type f \( -name "pulp-test-$t" -o -name "pulp-test-$t.exe" \) | head -1)
  echo "##### $t"; timeout 600 "$exe" 2>&1 | tail -15 || bad=1
done
printf 'a preset\n' > ../preset.txt
[ -z "$windows" ] || export PATH="$PATH:/c/Program Files (x86)/NSIS"
echo "##### pulp ship package"
"$cli" ship package --product PulpGain --add-file "../preset.txt=data/presets/" || bad=1
echo "##### artifacts"; ls -l artifacts
if [ -n "$windows" ]; then
  nsi=$(find . -name '*.nsi' | head -1); [ -z "$nsi" ] || cat "$nsi"
  for f in artifacts/*-setup.exe; do 7z l "$f" | tail -30; done
else
  for f in artifacts/*.deb; do dpkg-deb -I "$f"; dpkg-deb -c "$f"; done
  echo "##### install, move the build folder away, run"
  pkg=$(dpkg-deb -f artifacts/*.deb Package)
  sudo apt-get install -y -qq "./$(ls artifacts/*.deb | head -1)" > /dev/null || bad=1
  tree=$PWD; mv build ../build-moved
  app=$(dpkg -L "$pkg" | grep "^/usr/lib/$pkg/" | head -1)
  echo "program: $app"; file "$app" | cut -c1-200
  readelf -d "$app" | grep -E 'NEEDED|PATH' || true
  ldd "$app" > ../ldd.txt; cat ../ldd.txt
  if grep -E "not found|$tree" ../ldd.txt; then echo "NOT: the installed program depends on the build folder"; bad=1; fi
  cmd=$(dpkg -L "$pkg" | grep '^/usr/bin/' | head -1); echo "command: $cmd"
  timeout 10 "$cmd" > ../run.txt 2>&1; echo "exit $?"; head -20 ../run.txt
  grep -q 'PulpGain Standalone' ../run.txt || bad=1
  sudo apt-get remove -y -qq "$pkg" > /dev/null; test ! -e "$app" || { echo "NOT: left behind $app"; bad=1; }
  mv ../build-moved build
fi
if [ -n "$windows" ]; then
  powershell -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w "$GITHUB_WORKSPACE/.github/pulp-ship-package/install.ps1")" -Publisher "Proof Audio Co" || bad=1
  rm -f artifacts/*-setup.exe
  "$cli" ship package --product PulpGain --manufacturer 'Proof "Quoted" / Co' --add-file "../preset.txt=data/presets/" || bad=1
  powershell -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w "$GITHUB_WORKSPACE/.github/pulp-ship-package/install.ps1")" -Publisher 'quoted' || bad=1
fi
exit $bad
