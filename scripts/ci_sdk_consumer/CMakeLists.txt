cmake_minimum_required(VERSION 3.24)
project(VellumCiSdkConsumer LANGUAGES CXX)

# Configures and links against ONE installed Vellum prefix, VELLUM_SDK_PREFIX.
# CI builds this before it uploads the SDK, so a tree without headers, libraries
# or a resolvable package never ships under the SDK name. It is built, not run.
#
# Discovery is bound to that prefix: a cached Vellum_DIR is cleared, and the
# search uses only the prefix's own package directory, so Vellum_DIR,
# Vellum_ROOT, CMAKE_PREFIX_PATH and the user package registry cannot supply a
# different Vellum. The resolved location is then checked.
if(NOT VELLUM_SDK_PREFIX)
    message(FATAL_ERROR "VELLUM_SDK_PREFIX must name the staged SDK prefix")
endif()
file(REAL_PATH "${VELLUM_SDK_PREFIX}" _sdk_prefix)
set(_sdk_package_dir "${_sdk_prefix}/lib/cmake/Vellum")
unset(Vellum_DIR CACHE)
find_package(Vellum CONFIG REQUIRED PATHS "${_sdk_package_dir}" NO_DEFAULT_PATH)
file(REAL_PATH "${Vellum_DIR}" _resolved_dir)
if(NOT _resolved_dir STREQUAL _sdk_package_dir)
    message(FATAL_ERROR
        "Vellum resolved to ${_resolved_dir}, not the staged SDK at ${_sdk_package_dir}")
endif()
add_executable(vellum-ci-sdk-consumer main.cpp)
target_compile_features(vellum-ci-sdk-consumer PRIVATE cxx_std_20)
target_link_libraries(vellum-ci-sdk-consumer PRIVATE Vellum::Runtime)
