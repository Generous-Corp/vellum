# Gives a Windows mirror DLL an export list. A DLL exports nothing by default,
# and a mirror image holds no object of its own: its code is the whole-archived
# static libraries named here, which CMake's export-everything option does not
# scan. windows_exports.py lists what those archives define, so the image has
# an import library for its dependents.
#
#   vellum_mirror_windows_export_def(<image> <library-name> <reserved> <archive-target>...)
#
# <reserved> export slots are held back for symbols the image exports outside
# the list: 1 for a unit image (its dllexport anchor), 0 for the Skia provider.
#
# The Skia provider takes the archives of every Skia unit, so each unit adds
# its archives with vellum_mirror_windows_provider_collect, and the list is
# made once with vellum_mirror_windows_provider_export_def.
function(vellum_mirror_windows_provider_collect)
    set_property(GLOBAL APPEND PROPERTY VELLUM_PROVIDER_EXPORT_TARGETS ${ARGN})
endfunction()

#   vellum_mirror_windows_provider_export_def(<image> <library-name> <reserved>
#       [C_API_TARGETS <imported-archive>... C_API_PREFIX <prefix>])
#
# C_API_TARGETS name archives the provider links but does not whole-archive
# (Dawn): only their symbols starting with C_API_PREFIX (wgpu) are exported.
function(vellum_mirror_windows_provider_export_def image library_name reserved)
    get_property(collected GLOBAL PROPERTY VELLUM_PROVIDER_EXPORT_TARGETS)
    if(collected)
        list(REMOVE_DUPLICATES collected)
    endif()
    vellum_mirror_windows_export_def("${image}" "${library_name}" "${reserved}" ${collected} ${ARGN})
endfunction()

function(vellum_mirror_windows_export_def image library_name reserved)
    cmake_parse_arguments(PARSE_ARGV 3 ARG "" "C_API_PREFIX" "C_API_TARGETS")
    set(archives)
    foreach(archive_target IN LISTS ARG_UNPARSED_ARGUMENTS)
        # A static library that a later directory adds has no type yet. Its file
        # is resolved when CMake generates, which fails if it never appears.
        set(archive_type "STATIC_LIBRARY")
        if(TARGET "${archive_target}")
            get_target_property(archive_type "${archive_target}" TYPE)
        endif()
        if(archive_type STREQUAL "STATIC_LIBRARY")
            list(APPEND archives "$<TARGET_FILE:${archive_target}>")
        endif()
    endforeach()
    set(c_api_args)
    foreach(c_api_target IN LISTS ARG_C_API_TARGETS)
        list(APPEND c_api_args --c-api-archive "$<TARGET_FILE:${c_api_target}>")
    endforeach()
    if(c_api_args)
        list(PREPEND c_api_args --c-api-prefix "${ARG_C_API_PREFIX}")
    endif()
    get_filename_component(linker_dir "${CMAKE_LINKER}" DIRECTORY)
    find_program(VELLUM_DUMPBIN dumpbin HINTS "${linker_dir}")
    if(NOT VELLUM_DUMPBIN)
        if(CMAKE_HOST_WIN32)
            message(FATAL_ERROR "dumpbin not found next to the linker (${linker_dir}); "
                "it lists the symbols each Windows mirror image exports")
        endif()
        # Configuring for Windows from another host (the platform probe does):
        # nothing builds here, so the tool is named and resolved when it runs.
        set(VELLUM_DUMPBIN dumpbin)
    endif()
    set(export_def "${CMAKE_CURRENT_BINARY_DIR}/${image}.def")
    add_custom_command(OUTPUT "${export_def}"
        COMMAND "${Python3_EXECUTABLE}" -I "${PROJECT_SOURCE_DIR}/tools/mirror/windows_exports.py"
            --dumpbin "${VELLUM_DUMPBIN}" --library "${library_name}"
            --output "${export_def}" --reserve ${reserved} ${c_api_args} ${archives}
        DEPENDS ${ARG_UNPARSED_ARGUMENTS} "${PROJECT_SOURCE_DIR}/tools/mirror/windows_exports.py"
        COMMENT "Listing the exports of ${image}"
        VERBATIM)
    target_sources("${image}" PRIVATE "${export_def}")
endfunction()
