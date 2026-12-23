#!/usr/bin/env bash
set -euo pipefail
test "$(uname -m)" = aarch64
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential cmake curl llvm ninja-build pkg-config unzip \
  libasound2-dev libdbus-1-dev libdrm-dev libegl1-mesa-dev libfontconfig1-dev \
  libfreetype-dev libpng-dev libgbm-dev libgl1-mesa-dev libglib2.0-dev \
  libvulkan-dev libwayland-dev libx11-dev libxcursor-dev libxext-dev \
  libxfixes-dev libxi-dev libxinerama-dev libxkbcommon-dev libxrandr-dev \
  libxrender-dev libxss-dev libxtst-dev wayland-protocols
