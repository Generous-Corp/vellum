#!/usr/bin/env bash
# Install what a Linux SDK build needs: install_linux_sdk_deps.sh PLATFORM [--validate]
#
# --validate also prepares the installed-SDK check. That check draws a scene and
# opens an application on a virtual display, so it gets one, and Mesa's software Vulkan driver and no other, and the record beside
# its receipts says that no hardware drew it.
set -euo pipefail
case "$1" in
  linux-x64) machine=x86_64 ;;
  linux-arm64) machine=aarch64 ;;
  *) echo "not a Linux SDK platform: $1" >&2; exit 2 ;;
esac
test "$(uname -m)" = "$machine"
packages=()
if [ "${2:-}" = --validate ]; then packages=(mesa-vulkan-drivers xvfb); fi
as_root=()
if [ "$(id -u)" != 0 ]; then as_root=(sudo); fi
# The linux-x64 SDK is built on Ubuntu 22.04, whose own compiler is too old. A
# later release has GCC 13, and the check of a finished SDK installs no compiler
# from outside Ubuntu on this machine (check_linux_x64_sdk.sh).
if [ "$1" = linux-x64 ] && [ "${2:-}" != --validate ] && grep -qx 'VERSION_ID="22.04"' /etc/os-release; then
  bash "$(dirname "$0")/select_gcc13.sh"
fi
"${as_root[@]}" apt-get update
"${as_root[@]}" apt-get install -y --no-install-recommends \
  build-essential cmake curl ninja-build pkg-config unzip \
  libasound2-dev libdbus-1-dev libdrm-dev libegl1-mesa-dev libfontconfig1-dev \
  libfreetype-dev libpng-dev libgbm-dev libgl1-mesa-dev libglib2.0-dev \
  libvulkan-dev libwayland-dev libx11-dev libxcursor-dev libxext-dev \
  libxfixes-dev libxi-dev libxinerama-dev libxkbcommon-dev libxrandr-dev \
  libxrender-dev libxss-dev libxtst-dev wayland-protocols \
  ${packages[@]+"${packages[@]}"}
if [ "${2:-}" = --validate ]; then
  drivers=(/usr/share/vulkan/icd.d/lvp_icd*.json)
  test "${#drivers[@]}" -eq 1 && test -f "${drivers[0]}"
  {
    printf 'VK_DRIVER_FILES=%s\n' "${drivers[0]}"
    printf 'VK_ICD_FILENAMES=%s\n' "${drivers[0]}"
  } >> "$GITHUB_ENV"
  printf '{"hardware_readback": "omitted", "requested_vulkan_driver": "lavapipe"}\n' \
    > "$RUNNER_TEMP/trusted-installed-rendering.json"
fi
