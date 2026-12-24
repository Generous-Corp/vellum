cmake_minimum_required(VERSION 3.24)
project(VellumInstalledAndroid LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# The NDK toolchain limits find_package to the sysroot, so the SDK is named directly.
find_package(Vellum CONFIG REQUIRED
    PATHS "${VELLUM_SDK_PREFIX}/lib/cmake/Vellum" NO_DEFAULT_PATH NO_CMAKE_FIND_ROOT_PATH)

add_library(vellum_installed_test SHARED app.cpp window_host.cpp)
target_link_libraries(vellum_installed_test PRIVATE
    Vellum::Gpu Vellum::DawnHeaders Vellum::MirrorView_core Vellum::MirrorRender_2d
    Vellum::MirrorCanvas Vellum::MirrorFoundation android log)
target_link_options(vellum_installed_test PRIVATE LINKER:--no-undefined)
