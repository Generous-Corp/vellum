#!/bin/bash
# proof.sh baseline|lost|kept: build and install Pulp, build the app outside it, check it.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); want=$1; cd "$RUNNER_TEMP"
git clone -q --filter=blob:none https://github.com/Generous-Corp/pulp pulp; cd pulp
git checkout -q d8441b6eaf0ef29e77f034f41aaeb2f1ca03c9b9
args=(-DPULP_BUILD_TESTS=OFF -DPULP_BUILD_EXAMPLES=OFF)
if [ "$want" = baseline ]; then args+=(-DPULP_ENABLE_GPU=OFF)
else
  git apply --index "$here/standalone.patch"; tree=$(git write-tree); echo "standalone series: tree $tree"
  test "$tree" = cc37ce4db36ccae01f751f2936b7b2506e19a71b
  git apply --index "$here/adapter-1.patch" "$here/adapter-2.patch" "$here/adapter-3.patch"
  tree=$(git write-tree); echo "with the adapter patches: tree $tree"; test "$tree" = 8314e39950352b9006254037ceaca7166a867c37
  args+=(-DPULP_ENABLE_GPU=ON -DVellum_DIR="$VELLUM_DIR" -DPULP_ENABLE_PULP_VELLUM=ON
    -DPULP_ENABLE_PULP_VELLUM_AUDIO=ON -DPULP_ENABLE_PULP_VELLUM_GRAPH=ON
    -DPULP_ENABLE_PULP_VELLUM_COMPONENTS=ON -DPULP_UI_FROM_VELLUM_IN_TREE=ON)
fi
./setup.sh --ci --deps-only > ../setup.log 2>&1 || { tail -60 ../setup.log; exit 1; }
cmake -S . -B b -G Ninja -DCMAKE_BUILD_TYPE=Release "${args[@]}" > ../configure.log 2>&1 || { tail -80 ../configure.log; exit 1; }
cmake --build b --parallel 4 --target pulp-sdk-install-dependencies -- -k 0 > ../sdk-pulp.log 2>&1 || {
  grep -nE "error|FAILED|undefined" ../sdk-pulp.log | cut -c1-400 | head -40; exit 1; }
cmake --install b --prefix "$RUNNER_TEMP/pulp-sdk" > ../install.log 2>&1 || { tail -40 ../install.log; exit 1; }
cd ..; mv pulp pulp-hidden
cp -R "$here/app" app-src
cmake -S app-src -B app -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH="$RUNNER_TEMP/pulp-sdk" 2>&1 | tail -15
cmake --build app 2>&1 | tail -40 | cut -c1-600
exe=$(find "$RUNNER_TEMP/app" -type f -name 'Cursor App*' -perm -u+x ! -name '*.*' | head -1)
[ -n "$exe" ] || { find app -maxdepth 2 -type f -perm -u+x; exit 1; }
g++ -std=c++20 -O1 "$here/probe.cpp" -o probe -lX11 -lXtst -lXfixes
