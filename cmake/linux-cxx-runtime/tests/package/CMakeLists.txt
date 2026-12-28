# Finds the package in the top directory, again there, and in two directories
# below; one of Vellum's targets is global, as projects make them. Configuring
# must work and each target must carry the archive once.
cmake_minimum_required(VERSION 3.24)
project(vellum_linux_cxx_runtime_package LANGUAGES NONE)

macro(find_vellum)
    if(NOT TARGET Vellum::Foundation)
        add_library(Vellum::Foundation INTERFACE IMPORTED ${ARGN})
        set_property(TARGET Vellum::Foundation PROPERTY INTERFACE_LINK_LIBRARIES existing)
    endif()
    include("${CMAKE_SOURCE_DIR}/../../../VellumLinuxCxxRuntimePackage.cmake")
    vellum_link_linux_cxx_runtime("/sdk/lib/libruntime.a" Vellum::Foundation Vellum::Absent)
    get_target_property(_libraries Vellum::Foundation INTERFACE_LINK_LIBRARIES)
    get_target_property(_options Vellum::Foundation INTERFACE_LINK_OPTIONS)
    list(LENGTH _options _count)
    if(NOT _libraries STREQUAL "existing;/sdk/lib/libruntime.a" OR NOT _count EQUAL 3)
        message(FATAL_ERROR "Vellum::Foundation links ${_libraries} with ${_options}")
    endif()
endmacro()

add_subdirectory(other)
find_vellum(GLOBAL)
find_vellum()
add_subdirectory(plugin)
