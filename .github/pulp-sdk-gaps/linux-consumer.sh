#!/bin/bash
# linux-consumer.sh DISTRO: the fixed SDK on a clean machine. Fails on a fault.
set -euo pipefail
distro=$1; here=$(cd "$(dirname "$0")" && pwd)
say() { echo; echo "##### $*"; }
# The install line the fixed guide gives for this distribution.
line() { sed -n "s/^+sudo $1 \(.*\)\$/\1/p" "$here/fix/pulp.patch" | grep "$2" | head -1; }
case $distro in
ubuntu) p=$(line "apt-get install" build-essential); export DEBIAN_FRONTEND=noninteractive; apt-get update -qq; apt-get install -y -qq $p >/dev/null ;;
fedora) p=$(line "dnf install" gcc-c++); dnf install -y -q $p tar gzip findutils >/dev/null ;;
arch) p=$(line "pacman -S" base-devel); pacman -Syu --noconfirm --quiet $p >/dev/null ;;
esac
test -n "$p"; echo "documented packages: $p"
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
one audio_app; one GainPlain_CLAP; one GainEditor_CLAP
say "pulp doctor"; $prefix/bin/pulp-cpp doctor --only "dev headers"
say "what the built files need"
find build \( -name audio_app -o -name '*.clap' \) -type f | while read -r f; do n=$(readelf -d "$f" | grep NEEDED | sed 's/.*\[\(.*\)\]/\1/' | tr '\n' ' '); echo "$f: $n"; case $n in *libjack*) exit 1;; esac; done
./build/audio_app
