#!/bin/bash
# Throwaway: public Pulp main plus its X11 plug-in editor cases, against a Vellum SDK built on Ubuntu 22.04.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); platform=$1; hand=$2; cd "$RUNNER_TEMP"
git clone -q --filter=blob:none https://github.com/Generous-Corp/pulp pulp; cd pulp
git checkout -q f11f6587be84c9f60948bb452fa763dae8f1f7de
git apply "$here/handover.patch"; git apply "$here/x11.patch"; git apply "$here/x11b.patch"
export PULP_VELLUM=pinned PULP_VELLUM_SDK_ROOT="$RUNNER_TEMP/vsdk" PULP_VELLUM_SDK_CACHE="$RUNNER_TEMP/vcache"; mkdir "$PULP_VELLUM_SDK_CACHE"
sdk=$(ls "$RUNNER_TEMP"/a/vellum-sdk-*-"$platform".tar.gz 2>/dev/null || true)
test -n "$sdk"; if [ -n "$sdk" ]; then
  cp "$sdk" "$PULP_VELLUM_SDK_CACHE/"
  python3 - "$sdk" "$platform" <<'PY'
import hashlib, json, pathlib, re, sys
sys.path.insert(0, "tools/scripts")
from bundle_vellum_sdk import archive_manifest_digest
sdk, platform = pathlib.Path(sys.argv[1]), sys.argv[2]; lock = pathlib.Path("pulp.lock"); d = json.loads(lock.read_text())
tag = "v" + re.fullmatch(r"vellum-sdk-(\d+\.\d+\.\d+)-.*", sdk.name)[1]; digest = hashlib.sha256(sdk.read_bytes()).hexdigest()
d["vellum"]["tag"] = tag
d["vellum"]["sdk"] = {platform: {"url": f"https://github.com/Generous-Corp/vellum/releases/download/{tag}/{sdk.name}", "digest": digest,
                                 "manifest_digest": archive_manifest_digest(sdk, digest)}}
lock.write_text(json.dumps(d, indent=2) + "\n"); print(d["vellum"]["sdk"])
PY
fi
python3 tools/ci/install_linux_build_deps.py --profile native --extra-packages "xvfb mesa-vulkan-drivers libvulkan1 ninja-build libxtst-dev"
./setup.sh --ci --deps-only > ../setup.log 2>&1 || { tail -80 ../setup.log; exit 1; }
extra=(-DCMAKE_PROJECT_Pulp_INCLUDE="$here/plug/include.cmake") # the new SDK hands its own archive to Pulp
cmake -S . -B build-x11 -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF "${extra[@]}" -DPULP_GPU_AUDIO_EXACT_PROVIDER_PROOF=OFF \
  -DPULP_ENABLE_PULP_VELLUM=ON -DPULP_ENABLE_PULP_VELLUM_AUDIO=ON -DPULP_ENABLE_PULP_VELLUM_SCRIPTED=ON -DPULP_ENABLE_PULP_VELLUM_GRAPH=ON \
  -DPULP_ENABLE_PULP_VELLUM_COMPONENTS=ON -DPULP_UI_FROM_VELLUM_IN_TREE=ON > ../configure.log 2>&1 || { grep -v "^--" ../configure.log | tail -60; exit 1; }
cmake --build build-x11 --target pulp-test-editor-formats-x11 OpenProbe_CLAP OpenProbe_VST3 --parallel 4 > ../build.log 2>&1 || { grep -nE "error|undefined|FAILED" ../build.log | head -40; tail -20 ../build.log; exit 1; }
bin=$(find build-x11 -name pulp-test-editor-formats-x11 -type f); test -x "$bin"; ldd "$bin" | grep -iE "vellum|stdc|not found"
clap=$(find build-x11 -name 'OpenProbe*.clap' | head -1); [ -f "$clap" ] || clap=$(find "$clap" -type f -name 'OpenProbe*' | head -1)
vst3=$(find build-x11 -path '*vst3*' -name 'OpenProbe.so' -type f | head -1); test -f "$clap"; test -f "$vst3"
v3=$(find -L external/vst3sdk -maxdepth 0); g++ -std=c++20 -O1 -DRELEASE=1 -static-libstdc++ -static-libgcc "$here/open_plugin.cpp" "$v3/pluginterfaces/base/funknown.cpp" "$v3/pluginterfaces/base/coreiids.cpp" \
  -I"$v3" -I"$(dirname "$(dirname "$(find build-x11 "${FETCHCONTENT_BASE_DIR:-build-x11}" "$HOME/.cache" -path '*clap/clap.h' 2>/dev/null | head -1)")")" -o "$RUNNER_TEMP/open-plugin" -lX11 -ldl
if [ "$hand" = new ]; then t=$GITHUB_WORKSPACE/cmake/linux-cxx-runtime/tests; l=$(find "$RUNNER_TEMP/vsdk" -name libvellum-linux-cxx-runtime.a | head -1); test -f "$l"; nm "$l" | grep -E ' [TtWw] '
  g++ -std=c++20 -fPIC -shared "$t/throwing_library.cpp" "$l" -o "$RUNNER_TEMP/vsdk/libthrows.so"
  g++ -std=c++20 "$t/runtime_test.cpp" "$RUNNER_TEMP/vsdk/libthrows.so" "$l" -Wl,-rpath,"$RUNNER_TEMP/vsdk" -o "$RUNNER_TEMP/vsdk/runtime-test"
  python3 -I "$GITHUB_WORKSPACE/tools/mirror/check_elf_cxx_floor.py" "$clap" "$vst3" "$bin" "$RUNNER_TEMP/vsdk/libthrows.so" "$RUNNER_TEMP/vsdk/runtime-test" $(find "$RUNNER_TEMP/vsdk" -name '*.so*' -type f); fi
mkdir "$RUNNER_TEMP/out"; echo "pulp/$bin" > "$RUNNER_TEMP/out/bin"; printf '%s\n' "pulp/$clap" "pulp/$vst3" > "$RUNNER_TEMP/out/plugins"
for f in "$bin" "$clap" "$vst3" "$RUNNER_TEMP/open-plugin" $(find "$RUNNER_TEMP/vsdk" -name '*.so*' -type f); do
  echo "NEEDS $(basename "$f"): $(objdump -T "$f" | grep -oE '(GLIBCXX|CXXABI|GLIBC)_[0-9.]+' | sort -Vu | awk -F_ '{m[$1]=$0} END{for(k in m) printf "%s ", m[k]}')"; done
tar -C "$RUNNER_TEMP" -czf "$RUNNER_TEMP/out/t.tgz" --exclude='*.a' open-plugin "pulp/$bin" "$(dirname "pulp/$clap")" "$(dirname "pulp/$vst3")" vsdk
