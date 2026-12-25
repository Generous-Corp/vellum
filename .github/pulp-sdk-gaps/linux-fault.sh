#!/bin/bash
# linux-fault.sh DISTRO: what a new developer meets with the released SDK and
# only the packages the Linux guide names. Reports; does not judge.
set -uo pipefail
distro=$1; here=$(cd "$(dirname "$0")" && pwd); V=${PULP_V:-1.308.0}
R=https://github.com/Generous-Corp/pulp/releases/download/v$V
say() { echo; echo "##### $*"; }
case $distro in
ubuntu) export DEBIAN_FRONTEND=noninteractive; apt-get update -qq
  apt-get install -y -qq build-essential cmake git libasound2-dev libfontconfig-dev curl ca-certificates >/dev/null
  add() { apt-get install -y -qq "$@" >/dev/null; } ;;
fedora) dnf install -y -q gcc-c++ cmake git alsa-lib-devel fontconfig-devel curl tar gzip >/dev/null
  add() { dnf install -y -q "$@" >/dev/null; } ;;
arch) pacman -Syu --noconfirm --quiet base-devel cmake git alsa-lib fontconfig curl >/dev/null
  add() { pacman -S --noconfirm --quiet "$@" >/dev/null; } ;;
esac
c++ --version | head -1; cmake --version | head -1
mkdir -p /w/sdk /w/cli; cd /w
curl -fsSL $R/SHA256SUMS -o SHA256SUMS
for f in pulp-sdk-linux-x64.tar.gz pulp-linux-x64.tar.gz; do curl -fsSL $R/$f -o $f; grep " $f\$" SHA256SUMS | sha256sum -c -; done
tar xzf pulp-sdk-linux-x64.tar.gz -C sdk; tar xzf pulp-linux-x64.tar.gz -C cli
prefix=$(dirname "$(find /w/sdk -path '*lib/cmake/Pulp' | head -1)" | sed 's,/lib/cmake$,,'); echo "prefix $prefix"
pulp=$(find /w/cli -type f -name pulp | head -1); echo "cli $pulp"
say "absolute system paths in the exported targets"
grep -noE '/usr/lib[^;"> ]*' "$prefix"/lib/cmake/Pulp/PulpTargets*.cmake | sort | uniq -c
grep -noE 'LINK_ONLY:jack' "$prefix"/lib/cmake/Pulp/PulpTargets*.cmake | head -3
mkdir -p proj/src; cat > proj/src/gain.cpp <<'C'
#include <pulp/format/processor.hpp>
struct Gain : pulp::format::Processor {
  pulp::format::PluginDescriptor descriptor() const override { return {.name = "Gain Demo", .manufacturer = "Acme", .bundle_id = "com.acme.gain", .version = "1.0.0"}; }
  void define_parameters(pulp::state::StateStore&) override {}
  void prepare(const pulp::format::PrepareContext&) override {}
  void process(pulp::audio::BufferView<float>&, const pulp::audio::BufferView<const float>&, pulp::midi::MidiBuffer&, pulp::midi::MidiBuffer&, const pulp::format::ProcessContext&) override {}
};
std::unique_ptr<pulp::format::Processor> make_gain() { return std::make_unique<Gain>(); }
C
cat > proj/src/clap_entry.cpp <<'C'
#include <pulp/format/clap_entry.hpp>
std::unique_ptr<pulp::format::Processor> make_gain();
PULP_CLAP_PLUGIN(make_gain)
C
cat > proj/src/main.cpp <<'C'
#include <pulp/audio/device.hpp>
#include <cstdio>
int main() { auto s = pulp::audio::create_audio_system(); std::printf("audio system: %s, %zu devices\n", s ? "yes" : "no", s->enumerate_devices().size()); }
C
cat > proj/CMakeLists.txt <<'C'
cmake_minimum_required(VERSION 3.24)
project(Gain VERSION 1.0.0 LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 20)
find_package(Pulp REQUIRED)
set(PULP_PLUGIN_ENTRY_DIR "${CMAKE_CURRENT_SOURCE_DIR}/src")
add_executable(audio_app src/main.cpp)
target_link_libraries(audio_app PRIVATE Pulp::audio)
pulp_add_plugin(GainPlain NO_EDITOR SOURCES src/gain.cpp FORMATS CLAP PLUGIN_NAME "Gain Plain" BUNDLE_ID com.acme.plain MANUFACTURER Acme VERSION 1.0.0)
pulp_add_plugin(GainEditor SOURCES src/gain.cpp FORMATS CLAP PLUGIN_NAME "Gain Editor" BUNDLE_ID com.acme.editor MANUFACTURER Acme VERSION 1.0.0)
C
try() { # label
  say "$1"; rm -rf build; cmake -S proj -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH="$prefix" > cfg.log 2>&1 || { echo "CONFIGURE FAILED"; tail -25 cfg.log; return; }
  for t in audio_app GainPlain_CLAP GainEditor_CLAP; do
    if cmake --build build --target $t -j4 > b.log 2>&1; then echo "$t: OK"; else echo "$t: FAILED"; grep -E 'cannot find|No rule|undefined ref|error' b.log | sort -u | cut -c1-240 | head -8; fi; done
}
try "documented packages only"
"$pulp" doctor 2>&1 | grep -iE 'alsa|jack|x11|fontconfig' | head
case $distro in ubuntu) x="libx11-dev libxext-dev libsm-dev libice-dev"; j=libjack-jackd2-dev;; fedora) x="libX11-devel libXext-devel libSM-devel libICE-devel"; j=pipewire-jack-audio-connection-kit-devel;; arch) x="libx11 libxext libsm libice"; j=jack2;; esac
add $j; try "plus JACK ($j)"
add $x; try "plus X11 ($x)"
if [ $distro != ubuntu ]; then mkdir -p /usr/lib/x86_64-linux-gnu
  for l in X11 Xext SM ICE; do ln -sf "$(ldconfig -p | grep -oE "/[^ ]*lib$l\.so$" | head -1 || true)" /usr/lib/x86_64-linux-gnu/lib$l.so; done; ls -l /usr/lib/x86_64-linux-gnu/lib{X11,Xext,SM,ICE}.so
  try "plus links at the Debian paths"; fi
if [ $distro = fedora ]; then dnf install -y -q --allowerasing jack-audio-connection-kit-devel >/dev/null 2>&1; echo "jack-audio-connection-kit-devel exit $?"; try "plus Fedora's other JACK package"; fi
say "what the built files need"
find build -name audio_app -type f -o -name '*.clap' -type f | while read -r f; do echo "$f: $(readelf -d "$f" | grep NEEDED | sed 's/.*\[\(.*\)\]/\1/' | tr '\n' ' ')"; done
[ -x build/audio_app ] && ./build/audio_app 2>&1 | tail -3
add git-lfs; git lfs install; say "pulp create"; mkdir -p /w/c; cd /w/c; git config --global user.name probe; git config --global user.email probe@example.invalid
(timeout 300 "$pulp" create vdemo --ui vellum --no-build; echo "create --ui vellum exit $?") 2>&1 | tail -15
(timeout 1500 "$pulp" create demo; echo "create exit $?") > create.log 2>&1; tail -45 create.log | cut -c1-240
if cd demo 2>/dev/null; then (timeout 900 "$pulp" build; echo "build exit $?") 2>&1 | tail -6 | cut -c1-240; (timeout 600 "$pulp" ship package --version 1.0.0; echo "package exit $?") 2>&1 | tail -8 | cut -c1-240; ls -l artifacts; fi; cd /w
if [ -x build/audio_app ]; then say "the app without libjack"; mkdir /hidden; for l in $(find / -xdev -name 'libjack.so.0*' 2>/dev/null); do mv "$l" /hidden/; done; ldconfig; ./build/audio_app; echo "exit $?"; fi
say "Vellum in the SDK"; grep -rlE 'Pulp::vellum|pulp-vellum' "$prefix"/lib/cmake "$prefix"/lib 2>/dev/null | head -5; echo "(end of list)"
grep -hiE "vellum" "$prefix"/lib/cmake/Pulp/PulpSdkProvenance.cmake | head -8; grep -cE "add_library\\(Pulp::vellum" "$prefix"/lib/cmake/Pulp/PulpTargets.cmake
say "links and dialogs"; mkdir -p fake; cat > fake/xdg-open <<'S'
#!/bin/sh
echo "xdg-open $1 LD_LIBRARY_PATH=[${LD_LIBRARY_PATH}]" >> /w/opened.txt
S
chmod +x fake/xdg-open; : > opened.txt
cmake -S "$here/probe" -B pb -DCMAKE_PREFIX_PATH="$prefix" > pb.log 2>&1 && cmake --build pb > pb2.log 2>&1 || { tail -20 pb.log pb2.log; }
LD_LIBRARY_PATH=/ardour/lib PATH=/w/fake:$PATH ./pb/platform_probe /w; echo "exit $?"; echo "launched:"; cat opened.txt
if [ $distro = ubuntu ]; then say "deb with a normal product name"
  mkdir -p ship/build/CLAP; touch ship/build/CMakeCache.txt; f=$(find build -name '*.clap' -type f | head -1); cp "$f" "ship/build/CLAP/Gain Demo.clap"; cp "$f" "ship/build/CLAP/$(basename "$f")" 2>/dev/null; rm -f "ship/build/CLAP/$(basename "$f")"
  cp proj/CMakeLists.txt ship/; printf '[pulp]\nsdk_version = "%s"\n' $V > ship/pulp.toml
  (cd ship && "$pulp" ship package --version 1.0.0; echo "exit $?"; ls -l artifacts)
  mkdir -p d/DEBIAN; printf 'Package: Gain Demo\nVersion: 1.0.0\nArchitecture: amd64\nMaintainer: Pulp\nDescription: Gain Demo audio plugin\n' > d/DEBIAN/control; dpkg-deb --build d x.deb; echo "dpkg-deb exit $?"; fi
exit 0
