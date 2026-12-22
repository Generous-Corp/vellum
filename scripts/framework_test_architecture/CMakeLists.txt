cmake_minimum_required(VERSION 3.25)
project(FrameworkTestArchitecture LANGUAGES NONE)

set(CMAKE_SYSTEM_NAME "${TEST_SYSTEM}")
set(CMAKE_HOST_SYSTEM_PROCESSOR "${TEST_HOST}")
set(CMAKE_OSX_ARCHITECTURES "${TEST_ARCH}")
set(VELLUM_MACOS_DEPLOYMENT_TARGET 13.3)
get_filename_component(PROJECT_SOURCE_DIR "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)

# Supply the link dependencies and generator rules needed to inspect the
# real framework test targets without compiling sources or loading a renderer.
foreach(unit IN ITEMS MirrorCanvas MirrorDesign_import MirrorFoundation MirrorRender_2d
        MirrorState_core MirrorView_core MirrorView_script Value)
    add_library(Vellum::${unit} INTERFACE IMPORTED)
endforeach()
add_library(VellumGpuRuntime::Device INTERFACE IMPORTED)
add_library(VellumGpuRuntime::Dawn INTERFACE IMPORTED)
add_library(Vellum::DawnHeaders INTERFACE IMPORTED)
add_library(vellum-mirror-render-2d INTERFACE IMPORTED)
add_library(vellum-skia-dawn-provider SHARED IMPORTED)
add_library(pulp-design-import STATIC IMPORTED)
set_property(TARGET vellum-skia-dawn-provider PROPERTY IMPORTED_LOCATION
    "${CMAKE_CURRENT_BINARY_DIR}/libvellum-skia-dawn-provider.dylib")
set_property(TARGET pulp-design-import PROPERTY IMPORTED_LOCATION
    "${CMAKE_CURRENT_BINARY_DIR}/libpulp-design-import.a")
set(CMAKE_NM "${CMAKE_COMMAND}")
set(CMAKE_CXX_COMPILER "${CMAKE_COMMAND}")
set(CMAKE_CXX_LINK_EXECUTABLE "${CMAKE_COMMAND} -E false")

set(test_source_dir "${PROJECT_SOURCE_DIR}/tools/framework-tests")
add_subdirectory("${test_source_dir}" framework-tests)
get_property(targets DIRECTORY "${test_source_dir}" PROPERTY BUILDSYSTEM_TARGETS)
foreach(target IN LISTS targets)
    set_property(TARGET "${target}" PROPERTY LINKER_LANGUAGE CXX)
    get_target_property(architecture "${target}" OSX_ARCHITECTURES)
    if(NOT architecture STREQUAL EXPECTED_ARCH)
        message(FATAL_ERROR "${target} has OSX_ARCHITECTURES='${architecture}', expected '${EXPECTED_ARCH}'")
    endif()
endforeach()
