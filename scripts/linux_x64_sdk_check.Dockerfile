# The two systems check_linux_x64_sdk.sh runs in. The digest names one Ubuntu
# 22.04 image; its packages come from Ubuntu's own signed archive.

# A desktop without a compiler: Ubuntu's own C and C++ libraries.
FROM ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f AS untouched
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates python3.11 \
    libasound2 libdbus-1-3 libdrm2 libegl1 libfontconfig1 libfreetype6 libgbm1 libgl1 libglib2.0-0 libpng16-16 \
    libvulkan1 libwayland-client0 libwayland-cursor0 libwayland-egl1 libx11-6 libx11-xcb1 libxcursor1 libxext6 \
    libxfixes3 libxi6 libxinerama1 libxkbcommon0 libxrandr2 libxrender1 libxss1 libxtst6 mesa-vulkan-drivers xvfb

# The same with the locked GCC 13, which replaces the C++ library.
FROM untouched AS compiler
COPY install_linux_sdk_deps.sh select_gcc13.sh linux_x64_gcc13.sha256 /setup/
RUN bash /setup/install_linux_sdk_deps.sh linux-x64
# The SDK's package needs a newer CMake than Ubuntu 22.04 has.
RUN curl -fsSL --retry 5 --retry-all-errors -o /setup/cmake.tar.gz \
      https://github.com/Kitware/CMake/releases/download/v4.3.3/cmake-4.3.3-linux-x86_64.tar.gz \
    && echo "927b2368a946c37269c3a66225ab00544e756459cdd0b5d0da438694fb9ff802  /setup/cmake.tar.gz" | sha256sum --check --strict \
    && tar -xzf /setup/cmake.tar.gz -C /usr/local --strip-components=1 \
    && ln -s /usr/bin/python3.11 /usr/local/bin/python3
