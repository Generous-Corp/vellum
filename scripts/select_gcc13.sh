#!/usr/bin/env bash
# Make GCC 13 the default compiler on an Ubuntu 22.04 runner.
#
# The linux-x64 SDK is built on 22.04 so that it needs glibc 2.35 and no newer.
# That image's own GCC 11 has no <format>. The compiler does not change which
# glibc the objects link. The few C++ library functions that its headers use and
# 22.04's library lacks are in cmake/linux-cxx-runtime, which the SDK links in.
set -euo pipefail
. /etc/os-release
test "$ID $VERSION_ID" = "ubuntu 22.04" || { echo "GCC 13 is selected on Ubuntu 22.04 only, not $ID $VERSION_ID" >&2; exit 2; }
for attempt in 1 2 3; do
  if sudo add-apt-repository -y ppa:ubuntu-toolchain-r/test && sudo apt-get update &&
      sudo apt-get install -y --no-install-recommends gcc-13 g++-13; then break; fi
  test "$attempt" -lt 3 || { echo "could not install GCC 13" >&2; exit 1; }
  sleep $((attempt * 10))
done
for pair in gcc:gcc g++:g++ cc:gcc c++:g++; do
  sudo update-alternatives --install "/usr/bin/${pair%:*}" "${pair%:*}" "/usr/bin/${pair#*:}-13" 200
  sudo update-alternatives --set "${pair%:*}" "/usr/bin/${pair#*:}-13"
done
# The archive drops superseded versions, so none is pinned; the log names the one used.
dpkg-query -W -f '${Package} ${Version}\n' g++-13 libstdc++-13-dev libstdc++6
for compiler in cc c++; do
  test "$("$compiler" -dumpversion)" = 13 || { echo "$compiler is not GCC 13" >&2; exit 1; }
done
