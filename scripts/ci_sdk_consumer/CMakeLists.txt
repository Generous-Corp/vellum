cmake_minimum_required(VERSION 3.24)
project(VellumCiSdkConsumer LANGUAGES CXX)

# Configures and links against an installed Vellum prefix (CMAKE_PREFIX_PATH).
# CI builds this before it uploads the SDK, so a tree without headers, libraries
# or a resolvable package never ships under the SDK name. It is built, not run.
find_package(Vellum CONFIG REQUIRED)
add_executable(vellum-ci-sdk-consumer main.cpp)
target_compile_features(vellum-ci-sdk-consumer PRIVATE cxx_std_20)
target_link_libraries(vellum-ci-sdk-consumer PRIVATE Vellum::Runtime)
