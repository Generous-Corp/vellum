#!/usr/bin/env bash
# Install what a Linux SDK build needs: install_linux_sdk_deps.sh PLATFORM [--validate]
#
# --validate also prepares the installed-SDK check. That check draws one scene,
# so it gets Mesa's software Vulkan driver. It also reads the Mach-O view-audio
# archive, so `nm` and `c++filt` resolve to LLVM's tools in later steps: GNU nm
# reads a different symbol list from the same archive.
set -euo pipefail
case "$1" in
  linux-x64) machine=x86_64 ;;
  linux-arm64) machine=aarch64 ;;
  *) echo "not a Linux SDK platform: $1" >&2; exit 2 ;;
esac
test "$(uname -m)" = "$machine"
packages=()
if [ "${2:-}" = --validate ]; then packages=(mesa-vulkan-drivers); fi
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential cmake curl llvm ninja-build pkg-config unzip \
  libasound2-dev libdbus-1-dev libdrm-dev libegl1-mesa-dev libfontconfig1-dev \
  libfreetype-dev libpng-dev libgbm-dev libgl1-mesa-dev libglib2.0-dev \
  libvulkan-dev libwayland-dev libx11-dev libxcursor-dev libxext-dev \
  libxfixes-dev libxi-dev libxinerama-dev libxkbcommon-dev libxrandr-dev \
  libxrender-dev libxss-dev libxtst-dev wayland-protocols \
  ${packages[@]+"${packages[@]}"}
if [ "${2:-}" = --validate ]; then
  tools="$RUNNER_TEMP/llvm-tools"
  mkdir "$tools"
  ln -s "$(command -v llvm-nm)" "$tools/nm"
  ln -s "$(command -v llvm-cxxfilt)" "$tools/c++filt"
  for tool in nm c++filt; do
    "$tools/$tool" --version | grep -q LLVM || { echo "$tool is not LLVM's" >&2; exit 1; }
  done
  printf '%s\n' "$tools" >> "$GITHUB_PATH"
  drivers=(/usr/share/vulkan/icd.d/lvp_icd*.json)
  test "${#drivers[@]}" -eq 1 && test -f "${drivers[0]}"
  {
    printf 'VK_DRIVER_FILES=%s\n' "${drivers[0]}"
    printf 'VK_ICD_FILENAMES=%s\n' "${drivers[0]}"
  } >> "$GITHUB_ENV"
fi
