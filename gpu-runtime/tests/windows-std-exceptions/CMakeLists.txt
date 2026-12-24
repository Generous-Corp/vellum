cmake_minimum_required(VERSION 3.24)
project(GpuRuntimeWindowsStdExceptions LANGUAGES CXX)

find_package(VellumGpuRuntime ${EXPECTED_VERSION} EXACT REQUIRED COMPONENTS Device)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
# The locked archives use the static runtime.
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
# Without inlining, the throw calls whichever constructor the linker kept.
add_compile_options(/Ob0)

add_library(thrower STATIC throw.cpp)
add_library(wrapper STATIC use_dawn.cpp)
target_link_libraries(wrapper PRIVATE VellumGpuRuntime::Device)

function(add_program name)
    add_executable(${name} main.cpp)
    target_link_libraries(${name} PRIVATE ${ARGN})
    target_link_options(${name} PRIVATE "LINKER:/MAP:${CMAKE_BINARY_DIR}/${name}.map")
endfunction()

add_program(direct VellumGpuRuntime::Device thrower)
target_sources(direct PRIVATE use_dawn.cpp)
add_program(through-library wrapper thrower)

get_target_property(_dawn VellumGpuRuntime::Dawn IMPORTED_LOCATION)
get_target_property(_links VellumGpuRuntime::Dawn INTERFACE_LINK_LIBRARIES)
set(_unprotected_links ${_links})
list(FILTER _unprotected_links EXCLUDE REGEX "windows_std_exceptions[.]obj$")
get_target_property(_device VellumGpuRuntime::Device IMPORTED_LOCATION_RELEASE)
get_target_property(_bootstrap VellumGpuRuntime::Bootstrap IMPORTED_LOCATION_RELEASE)
if(_unprotected_links STREQUAL _links)
    message(FATAL_ERROR "VellumGpuRuntime::Dawn does not carry windows_std_exceptions.obj")
endif()
# Files rather than targets, so that CMake keeps this order.
add_program(thrower-last VellumGpuRuntime::DeviceApi
    "${_device}" "${_bootstrap}" "${_dawn}" ${_links} thrower)
target_sources(thrower-last PRIVATE use_dawn.cpp)
add_program(unprotected VellumGpuRuntime::DeviceApi
    "${_device}" "${_bootstrap}" "${_dawn}" ${_unprotected_links} thrower)
target_sources(unprotected PRIVATE use_dawn.cpp)

# What an archive does instead of throwing.
add_library(raiser STATIC raise.cpp)
target_compile_definitions(raiser PRIVATE _HAS_EXCEPTIONS=0)
add_executable(raise use_dawn.cpp)
target_link_libraries(raise PRIVATE VellumGpuRuntime::Device raiser)
target_link_options(raise PRIVATE "LINKER:/MAP:${CMAKE_BINARY_DIR}/raise.map" /SUBSYSTEM:CONSOLE)
