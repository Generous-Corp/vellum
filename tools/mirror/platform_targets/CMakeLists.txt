# Evaluates tools/mirror/VellumMirror.cmake for one target platform and writes
# the properties it produced to ${PROBE_REPORT}. Run by test_mirror_platform_targets.py.
cmake_minimum_required(VERSION 3.24)
project(MirrorPlatformProbe LANGUAGES C CXX)
# Restore the target identity after the configure-only probe has selected
# the host compiler without an Android NDK or an iOS SDK on Linux.
if(PROBE_TARGET_SYSTEM)
    set(CMAKE_SYSTEM_NAME "${PROBE_TARGET_SYSTEM}")
    set(CMAKE_SYSTEM_PROCESSOR "${PROBE_TARGET_PROCESSOR}")
endif()
if(CMAKE_HOST_SYSTEM_NAME STREQUAL "Linux")
    if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
        # Linux initialization does not set the Apple platform flags.
        set(APPLE TRUE)
        set(IOS TRUE)
    elseif(CMAKE_SYSTEM_NAME STREQUAL "Windows")
        # Model the SDK's MSVC naming on a host that defaults to MinGW.
        set(CMAKE_SHARED_LIBRARY_PREFIX "")
    endif()
endif()
set(CMAKE_INSTALL_LIBDIR lib)
set(CMAKE_INSTALL_BINDIR bin)
set(CMAKE_INSTALL_DATADIR share)

set(PROJECT_SOURCE_DIR "${PROBE_ROOT}")
list(PREPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_LIST_DIR}")
set(CMAKE_BUILD_TYPE Release)
set(VELLUM_MACOS_DEPLOYMENT_TARGET 13.0)
set(VELLUM_HAS_SKIA_DAWN ON)
set(VELLUM_SKIA_DIR "${CMAKE_CURRENT_BINARY_DIR}/skia")
set(_vellum_expected_archive_sha256 "probe")
set(VELLUM_ENABLE_MIRROR ON)
set(VELLUM_ENABLE_V8 ${PROBE_V8})
set(VELLUM_ENABLE_TRACING OFF)
set(VELLUM_ENABLE_GRAPHICS OFF)
set(VELLUM_ENABLE_GPU ON)
set(VELLUM_ENABLE_ADDRESS_SANITIZER OFF)

# What the parent project provides before it includes the module.
add_library(vellum-value INTERFACE)
add_library(Vellum::Value ALIAS vellum-value)
file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/provider.cpp" "int vellum_provider_probe;\n")
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    set(VELLUM_PROVIDER_CODE vellum-skia-dawn-provider-code)
    include("${PROBE_ROOT}/cmake/VellumIosStaticProvider.cmake")
    vellum_ios_add_static_provider("${CMAKE_CURRENT_BINARY_DIR}/provider.cpp")
else()
    set(VELLUM_PROVIDER_CODE vellum-skia-dawn-provider)
    add_library(vellum-skia-dawn-provider SHARED "${CMAKE_CURRENT_BINARY_DIR}/provider.cpp")
    # A host compiler may produce Mach-O while this configure-only probe targets
    # Linux. Avoid an install-time relink that would require an ELF binary.
    set_target_properties(vellum-skia-dawn-provider PROPERTIES BUILD_WITH_INSTALL_RPATH ON)
endif()
add_library(Vellum::SkiaDawnProvider ALIAS vellum-skia-dawn-provider)

# The module's export set names both, so the generate step needs them in it.
install(TARGETS vellum-value vellum-skia-dawn-provider EXPORT VellumMirrorTargets)

include("${PROBE_ROOT}/tools/mirror/VellumMirror.cmake")

set(_report "")
set(_targets vellum-mirror-foundation vellum-mirror-view-core vellum-mirror-view-script vellum-mirror-canvas
    pulp-view-core pulp-view-script pulp-render vellum-skia-dawn-provider)
# On macOS a unit's installed file comes from its forwarding image target.
foreach(_unit IN ITEMS view-core view-script canvas)
    if(TARGET vellum-mirror-${_unit}-image)
        list(APPEND _targets vellum-mirror-${_unit}-image)
    endif()
endforeach()
if(TARGET vellum-ios-auv3)
    list(APPEND _targets vellum-ios-auv3)
endif()
foreach(_target IN LISTS _targets)
    foreach(_property IN ITEMS TYPE INSTALL_RPATH LINK_OPTIONS OSX_ARCHITECTURES SOURCES
            LINK_LIBRARIES INTERFACE_LINK_LIBRARIES COMPILE_DEFINITIONS)
        get_target_property(_value "${_target}" ${_property})
        if(NOT _value)
            set(_value "")
        endif()
        string(APPEND _report "${_target}|${_property}|${_value}\n")
    endforeach()
endforeach()
string(APPEND _report "darwin|${_vellum_mirror_darwin}|\n")
string(APPEND _report "platform|identity|${VELLUM_MIRROR_PROBE_PLATFORM}\n")
file(WRITE "${PROBE_REPORT}" "${_report}")
