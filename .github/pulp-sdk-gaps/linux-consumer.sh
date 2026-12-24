#!/bin/bash
# linux-consumer.sh DISTRO: the fixed SDK on a clean machine. Fails on a fault.
set -euo pipefail
distro=$1; here=$(cd "$(dirname "$0")" && pwd)
say() { echo; echo "##### $*"; }
case $distro in
ubuntu) export DEBIAN_FRONTEND=noninteractive; apt-get update -qq
  apt-get install -y -qq build-essential cmake git libasound2-dev libfontconfig-dev >/dev/null
  x11() { apt-get install -y -qq libx11-dev >/dev/null; } ;;
fedora) dnf install -y -q gcc-c++ cmake git alsa-lib-devel fontconfig-devel tar gzip findutils >/dev/null
  x11() { dnf install -y -q libX11-devel >/dev/null; } ;;
arch) pacman -Syu --noconfirm --quiet base-devel cmake git alsa-lib fontconfig >/dev/null
  x11() { pacman -S --noconfirm --quiet libx11 >/dev/null; } ;;
esac
mkdir -p /w; cd /w; tar xzf /sdk/pulp-sdk-fixed.tar.gz; prefix=/w/sdk
say "exported targets"
if grep -nE '(^|[;"> :])/(usr|lib|lib64|opt)/[^;">]*\.(so|a)|LINK_ONLY:jack>' "$prefix"/lib/cmake/Pulp/PulpTargets*.cmake; then echo "a system path or jack"; exit 1; fi
grep -oE 'LINK_ONLY:X11>' "$prefix"/lib/cmake/Pulp/PulpTargets*.cmake | sort | uniq -c
# The project the fault script used.
sed -n "/^mkdir -p proj\/src/,/^try()/p" "$here/linux-fault.sh" | sed '$d' > proj.sh; . ./proj.sh
cmake -S proj -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_PREFIX_PATH="$prefix" > cfg.log 2>&1 || { tail -25 cfg.log; exit 1; }
one() { if cmake --build build --target $1 -j4 > b.log 2>&1; then echo "$1: OK"; else echo "$1: FAILED"; grep -E 'cannot find|No rule|undefined ref|error' b.log | sort -u | cut -c1-240 | head -8; return 1; fi; }
say "documented packages only"
find / -xdev -name 'libjack.so*' 2>/dev/null | sed 's/^/libjack present: /'
one audio_app; one GainPlain_CLAP; one GainEditor_CLAP || echo "(an editor needs the X11 headers and library)"
say "plus the X11 development package"; x11; one GainEditor_CLAP
say "what the built files need"
find build \( -name audio_app -o -name '*.clap' \) -type f | while read -r f; do n=$(readelf -d "$f" | grep NEEDED | sed 's/.*\[\(.*\)\]/\1/' | tr '\n' ' '); echo "$f: $n"; case $n in *libjack*) exit 1;; esac; done
./build/audio_app
