#!/usr/bin/env bash
# Make GCC 13 the default compiler on Ubuntu 22.04.
#
# The linux-x64 SDK is built on 22.04 so that it needs glibc 2.35 and no newer.
# That release's own GCC 11 has no <format>. The compiler does not change which
# glibc the objects link. The few C++ library functions that its headers use and
# 22.04's library lacks are in cmake/linux-cxx-runtime, which the SDK links in.
#
# linux_x64_gcc13.sha256 names every package file by its address and SHA-256:
# GCC 13 from the Ubuntu toolchain archive, and the runtime libraries it needs
# there. Only those files are installed, after their hashes match, and that
# archive is not added to apt. An address holds its file also after the archive
# has a newer version.
#
# To change the list, take the hashes from the archive's signed index, not from
# a downloaded file. In https://ppa.launchpadcontent.net/ubuntu-toolchain-r/test/ubuntu/dists/jammy
# check InRelease with gpgv against the key
# C8EC952E2A0E1FBDC5090F6A2C277A0A352154E5, compare the SHA-256 that it gives for
# main/binary-amd64/Packages.xz with that file, and copy each package's SHA256
# from there. The address of a file is on the package's Launchpad page.
#
# These packages replace the system's C++ library, so whether something runs on
# an untouched Ubuntu 22.04 is checked by check_linux_x64_sdk.sh, not here.
set -euo pipefail
. /etc/os-release
test "$ID $VERSION_ID" = "ubuntu 22.04" || { echo "GCC 13 is selected on Ubuntu 22.04 only, not $ID $VERSION_ID" >&2; exit 2; }
lock="$(cd "$(dirname "$0")" && pwd)/linux_x64_gcc13.sha256"
as_root=()
if [ "$(id -u)" != 0 ]; then as_root=(sudo); fi
# What the packages need from Ubuntu itself.
"${as_root[@]}" apt-get update
"${as_root[@]}" apt-get install -y --no-install-recommends ca-certificates curl binutils libc6-dev libgmp10 libisl23 libmpc3 libmpfr6 libzstd1 zlib1g
packages="$(mktemp -d)"
files=()
while read -r sha256 address; do
  file="$packages/${address##*/}"
  # A download may be tried again; a file with another hash never is.
  curl -fsSL --proto '=https' --proto-redir '=https' --retry 8 --retry-delay 15 --retry-all-errors --connect-timeout 20 -o "$file" "$address"
  printf '%s  %s\n' "$sha256" "$file" | sha256sum --check --quiet --strict
  files+=("$file")
done < "$lock"
test "${#files[@]}" -gt 0
# In one call, because the packages need each other. dpkg fetches nothing.
"${as_root[@]}" dpkg --install "${files[@]}"
for pair in gcc:gcc g++:g++ cc:gcc c++:g++; do
  "${as_root[@]}" update-alternatives --install "/usr/bin/${pair%:*}" "${pair%:*}" "/usr/bin/${pair#*:}-13" 200
  "${as_root[@]}" update-alternatives --set "${pair%:*}" "/usr/bin/${pair#*:}-13"
done
dpkg-query -W -f '${Package} ${Version}\n' g++-13 libstdc++-13-dev libstdc++6
for compiler in cc c++; do
  test "$("$compiler" -dumpfullversion)" = 13.4.0 || { echo "$compiler is not GCC 13.4.0" >&2; exit 1; }
done
