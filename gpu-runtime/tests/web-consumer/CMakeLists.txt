cmake_minimum_required(VERSION 3.24)
project(GpuRuntimeWebConsumer LANGUAGES CXX)

# A page that finds the installed browser package and computes with it.
find_package(VellumGpuRuntime ${EXPECTED_VERSION} EXACT REQUIRED COMPONENTS Device)

add_executable(gpu-runtime-web-consumer main.cpp)
# Dawn is named for the headers main.cpp includes.
target_link_libraries(gpu-runtime-web-consumer PRIVATE
    VellumGpuRuntime::Device VellumGpuRuntime::Dawn)
target_link_options(gpu-runtime-web-consumer PRIVATE
    -sMODULARIZE=1 -sEXPORT_ES6=1 -sENVIRONMENT=web --no-entry
    -sEXPORTED_FUNCTIONS=_start,_verdict)
