cmake_minimum_required(VERSION 3.24)

# This consumer proves the installed package from a real consumer project:
# the package resolves through find_package(Vellum CONFIG REQUIRED) on the
# system it was built for, and every other declared platform is refused by the
# package's platform guard (the installed binaries are built for one system).
# The real packaging gate also rejects an undeclared system. The per-platform
# generated target properties (rpath, provider path, editor host sources) are
# proved against VellumMirror.cmake itself by
# tools/mirror/test_mirror_platform_targets.py. No GPU-off platform link is made
# here: nothing in this script links a closure.
#
# VELLUM_MIRROR_CONSUMER_HOST_SYSTEM names the system the package was built
# for. It defaults to the host running this script and exists so a test can
# exercise the Linux and Windows branches from another host.
if(NOT DEFINED VELLUM_BUILD_DIR OR NOT DEFINED VELLUM_INSTALL_LIBDIR OR
   NOT DEFINED VELLUM_SOURCE_DIR)
    message(FATAL_ERROR "mirror export consumer paths were not supplied")
endif()
if(NOT DEFINED VELLUM_MIRROR_CONSUMER_HOST_SYSTEM OR VELLUM_MIRROR_CONSUMER_HOST_SYSTEM STREQUAL "")
    set(VELLUM_MIRROR_CONSUMER_HOST_SYSTEM "${CMAKE_HOST_SYSTEM_NAME}")
endif()

set(_work "${VELLUM_BUILD_DIR}/mirror-export-consumer")
set(_prefix "${_work}/prefix")
file(REMOVE_RECURSE "${_work}")
file(MAKE_DIRECTORY "${_work}/positive" "${_work}/negative")

execute_process(
    COMMAND "${CMAKE_COMMAND}" --install "${VELLUM_BUILD_DIR}" --prefix "${_prefix}"
    RESULT_VARIABLE _install_result OUTPUT_VARIABLE _install_stdout ERROR_VARIABLE _install_stderr)
if(NOT _install_result EQUAL 0)
    message(FATAL_ERROR "mirror export consumer install failed (${_install_result})\n"
        "${_install_stdout}\n${_install_stderr}")
endif()

# An absolute library directory is used as it is.
cmake_path(APPEND _prefix "${VELLUM_INSTALL_LIBDIR}" cmake/Vellum OUTPUT_VARIABLE _package_dir)
if(NOT EXISTS "${_package_dir}/VellumConfig.cmake" OR
   NOT EXISTS "${_prefix}/mirror/lib/cmake/VellumMirror/VellumMirrorTargets.cmake")
    message(FATAL_ERROR "the installed SDK has no Vellum mirror package")
endif()

file(WRITE "${_work}/positive/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumMirrorExportConsumer LANGUAGES CXX)
find_package(Vellum CONFIG REQUIRED)
if(NOT TARGET Vellum::MirrorView_core)
    message(FATAL_ERROR "the installed package did not export Vellum::MirrorView_core")
endif()
get_target_property(_links Vellum::MirrorView_core INTERFACE_LINK_LIBRARIES)
if(NOT "Vellum::Value" IN_LIST _links)
    message(FATAL_ERROR "the exported mirror target lost Vellum::Value: ${_links}")
endif()
if(NOT TARGET Vellum::SkiaDawnProvider)
    message(FATAL_ERROR "the installed package did not export Vellum::SkiaDawnProvider")
endif()
# On macOS a unit's package target is an interface on the provider, which
# holds its objects; elsewhere it is the unit's own library.
get_target_property(_view_type Vellum::MirrorView_core TYPE)
if(_view_type STREQUAL "INTERFACE_LIBRARY")
    if(NOT "Vellum::SkiaDawnProvider" IN_LIST _links)
        message(FATAL_ERROR "the exported mirror interface does not link the provider: ${_links}")
    endif()
    set(_image_target Vellum::SkiaDawnProvider)
else()
    set(_image_target Vellum::MirrorView_core)
endif()
get_target_property(_location ${_image_target} IMPORTED_LOCATION_RELEASE)
if(NOT _location)
    get_target_property(_location ${_image_target} IMPORTED_LOCATION_NOCONFIG)
endif()
if(NOT _location OR NOT EXISTS "${_location}")
    message(FATAL_ERROR "the exported mirror target has no installed image: ${_location}")
endif()
get_target_property(_canvas_links Vellum::MirrorCanvas INTERFACE_LINK_LIBRARIES)
if(NOT "Vellum::SkiaDawnProvider" IN_LIST _canvas_links)
    message(FATAL_ERROR "the exported canvas target lost Vellum::SkiaDawnProvider: ${_canvas_links}")
endif()
if(TARGET Vellum::MirrorUndeclared)
    message(FATAL_ERROR "the package exported an undeclared mirror target")
endif()
# The archive that lets a program run with Ubuntu 22.04's C++ library reaches
# also a program that uses only the smallest library.
if(VELLUM_LINUX_CXX_RUNTIME)
    get_target_property(_value_links Vellum::Value INTERFACE_LINK_LIBRARIES)
    list(FILTER _value_links INCLUDE REGEX "/libvellum-linux-cxx-runtime\\.a$")
    if(NOT _value_links OR NOT EXISTS "${_value_links}")
        message(FATAL_ERROR "the installed Vellum::Value does not link an installed C++ runtime archive: ${_value_links}")
    endif()
endif()
]=])
execute_process(
    COMMAND "${CMAKE_COMMAND}" -S "${_work}/positive" -B "${_work}/positive-build"
        "-DVellum_DIR=${_package_dir}" -DCMAKE_BUILD_TYPE=Release
        "-DVELLUM_LINUX_CXX_RUNTIME=${VELLUM_LINUX_CXX_RUNTIME}"
        -DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE -DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE
    RESULT_VARIABLE _positive_result OUTPUT_VARIABLE _positive_stdout ERROR_VARIABLE _positive_stderr)
if(NOT _positive_result EQUAL 0)
    message(FATAL_ERROR "installed mirror export configure failed (${_positive_result})\n"
        "${_positive_stdout}\n${_positive_stderr}")
endif()

# Each declared platform on a system other than the one this package was built
# for: the package refuses it, and says why, instead of importing images of the
# wrong format.
include("${VELLUM_SOURCE_DIR}/tools/mirror/VellumMirrorPlatform.cmake")
vellum_mirror_declared_platforms(_declared_platforms)
set(_checked_platforms 0)
foreach(_platform IN LISTS _declared_platforms)
    string(REPLACE "|" ";" _platform_parts "${_platform}")
    list(GET _platform_parts 0 _system)
    list(GET _platform_parts 1 _processor)
    if(_system STREQUAL VELLUM_MIRROR_CONSUMER_HOST_SYSTEM)
        continue()
    endif()
    string(TOLOWER "${_system}" _platform_name)
    file(MAKE_DIRECTORY "${_work}/refuse-${_platform_name}")
    file(WRITE "${_work}/refuse-${_platform_name}/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumMirrorPlatformRefusal LANGUAGES NONE)
# Set the target after project() so the package guard can run without a target SDK.
set(CMAKE_SYSTEM_NAME "${VELLUM_REFUSAL_SYSTEM}")
set(CMAKE_SYSTEM_PROCESSOR "${VELLUM_REFUSAL_PROCESSOR}")
find_package(Vellum CONFIG REQUIRED)
]=])
    execute_process(
        COMMAND "${CMAKE_COMMAND}" -S "${_work}/refuse-${_platform_name}"
            -B "${_work}/refuse-${_platform_name}-build"
            "-DVellum_DIR=${_package_dir}"
            -DCMAKE_SYSTEM_NAME=Generic
            "-DVELLUM_REFUSAL_SYSTEM=${_system}" "-DVELLUM_REFUSAL_PROCESSOR=${_processor}"
            -DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE -DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=FALSE
        RESULT_VARIABLE _refuse_result OUTPUT_VARIABLE _refuse_stdout ERROR_VARIABLE _refuse_stderr)
    string(REGEX REPLACE "[ \t\r\n]+" " " _refuse_text "${_refuse_stdout} ${_refuse_stderr}")
    if(_refuse_result EQUAL 0 OR NOT _refuse_text MATCHES "unsupported target platform")
        message(FATAL_ERROR "the ${VELLUM_MIRROR_CONSUMER_HOST_SYSTEM} package did not refuse a ${_system} consumer by its "
            "platform guard (${_refuse_result})\n${_refuse_stdout}\n${_refuse_stderr}")
    endif()
    math(EXPR _checked_platforms "${_checked_platforms} + 1")
endforeach()
if(_checked_platforms LESS 2)
    message(FATAL_ERROR "expected at least two platforms other than ${VELLUM_MIRROR_CONSUMER_HOST_SYSTEM} "
        "to be declared; checked ${_checked_platforms}")
endif()

file(WRITE "${_work}/negative/CMakeLists.txt" [=[
cmake_minimum_required(VERSION 3.24)
project(VellumMirrorExportNegative LANGUAGES NONE)
include("@VELLUM_SOURCE_DIR@/tools/mirror/VellumMirrorPlatform.cmake")
set(CMAKE_SYSTEM_NAME FreeBSD)
vellum_mirror_require_packaging()
]=])
file(READ "${_work}/negative/CMakeLists.txt" _negative_text)
string(REPLACE "@VELLUM_SOURCE_DIR@" "${VELLUM_SOURCE_DIR}" _negative_text "${_negative_text}")
file(WRITE "${_work}/negative/CMakeLists.txt" "${_negative_text}")
execute_process(
    COMMAND "${CMAKE_COMMAND}" -S "${_work}/negative" -B "${_work}/negative-build"
    RESULT_VARIABLE _negative_result OUTPUT_VARIABLE _negative_stdout ERROR_VARIABLE _negative_stderr)
string(REGEX REPLACE "[ \t\r\n]+" " " _negative_text "${_negative_stderr}")
if(_negative_result EQUAL 0)
    message(FATAL_ERROR "undeclared FreeBSD mirror platform unexpectedly configured successfully")
endif()
if(NOT _negative_text MATCHES "requires a verified platform closure")
    message(FATAL_ERROR "FreeBSD was refused for the wrong reason:\n${_negative_stderr}")
endif()
message(STATUS "installed mirror export, per-platform refusal, and FreeBSD packaging control: ok")
