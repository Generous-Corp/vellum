set -euo pipefail
# This step runs before checkout, so the retry is inline rather than
# tools/ci/apt-install-retry.sh (same behaviour: a stale index 404s a
# .deb mid-publish; refresh and retry, 3 attempts).
apt_install() {
  local n
  for n in 1 2 3; do
    if apt-get update && apt-get install -y --fix-missing --no-install-recommends "$@"; then
      return 0
    fi
    [ "$n" -lt 3 ] && { echo "apt install attempt $n failed; refreshing index" >&2; sleep $((5 * n)); }
  done
  return 1
}
apt_install ca-certificates gnupg software-properties-common
# Pulp's logging (core/runtime/log.hpp) includes <format>, which
# libstdc++ only ships from GCC 13. jammy's default is GCC 11 (no
# <format>) — ubuntu-latest builds fine because 24.04 defaults to GCC
# 13/14. Pull GCC 13 from the toolchain PPA and make it the default
# compiler. The compiler version does NOT change the target glibc: the
# objects still link against jammy's glibc, so the floor stays at the
# base-image level (measured by the --elf report step below).
add-apt-repository -y ppa:ubuntu-toolchain-r/test
apt_install \
  git git-lfs sudo curl xz-utils \
  build-essential gcc-13 g++-13 pkg-config binutils \
  unzip zip file lcov \
  python3 python3-pip
update-alternatives --install /usr/bin/gcc gcc /usr/bin/gcc-13 130
update-alternatives --install /usr/bin/g++ g++ /usr/bin/g++-13 130
update-alternatives --install /usr/bin/cc  cc  /usr/bin/gcc-13 130
update-alternatives --install /usr/bin/c++ c++ /usr/bin/g++-13 130
# jammy apt cmake (3.22) is below Pulp's 3.24 floor — use a pip wheel.
python3 -m pip install --no-cache-dir "cmake>=3.24"
# The workdir (/__w/pulp/pulp) is owned by the runner-host UID, not the
# container's root — so git-lfs's `git rev-parse` in setup.sh trips
# "detected dubious ownership". Trust the repo for every later git/git-lfs
# step (--system persists across steps regardless of HOME).
git config --system --add safe.directory '*'
git --version; cmake --version | head -1; g++ --version | head -1; git-lfs version || git lfs version || true
