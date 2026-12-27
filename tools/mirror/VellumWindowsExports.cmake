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
# Each rule names its own export budget. A unit image may fill the DLL limit of
# 65535. The provider stops at 60000, so that its growth is noticed before the
# linker fails.
#
# The Skia provider takes the archives of every Skia unit, so each unit adds
# its archives with vellum_mirror_windows_provider_collect, and the list is
# made once with vellum_mirror_windows_provider_export_def.
function(vellum_mirror_windows_provider_collect)
    set_property(GLOBAL APPEND PROPERTY VELLUM_PROVIDER_EXPORT_TARGETS ${ARGN})
endfunction()

#   vellum_mirror_windows_provider_export_def(<image> <library-name> <reserved>
#       [C_API_TARGETS <imported-archive>... C_API_PREFIX <prefix>]
#       [OWN_NAMESPACES <namespace>...])
#
# C_API_TARGETS name archives the provider links but does not whole-archive
# (Dawn): only their symbols starting with C_API_PREFIX (wgpu) are exported.
#
# The provider compiles objects of its own, so its list is written just before
# the link, from those objects and the collected archives, and is the DLL's
# whole export list: what windows_exports.py counts is what the DLL holds, so
# CMake's export-everything option is turned off for it. With
# OWN_NAMESPACES only Vellum's names are kept (see windows_exports.py). The
# linked DLL is then read back against the same budget.
function(vellum_mirror_windows_provider_export_def image library_name reserved)
    cmake_parse_arguments(PARSE_ARGV 3 ARG "" "C_API_PREFIX" "C_API_TARGETS;OWN_NAMESPACES")
    get_property(collected GLOBAL PROPERTY VELLUM_PROVIDER_EXPORT_TARGETS)
    if(collected)
        list(REMOVE_DUPLICATES collected)
    endif()
    _vellum_mirror_windows_archives(archives ${collected})
    set(inputs "$<TARGET_OBJECTS:${image}-objects>" ${archives})
    set(inputs_file "${CMAKE_CURRENT_BINARY_DIR}/${image}-exports-$<CONFIG>.inputs")
    file(GENERATE OUTPUT "${inputs_file}" CONTENT "$<JOIN:${inputs},\n>\n")
    set(filter_args)
    foreach(namespace IN LISTS ARG_OWN_NAMESPACES)
        list(APPEND filter_args --own-namespace "${namespace}")
    endforeach()
    set(c_api_args)
    foreach(c_api_target IN LISTS ARG_C_API_TARGETS)
        list(APPEND c_api_args --c-api-archive "$<TARGET_FILE:${c_api_target}>")
    endforeach()
    if(c_api_args)
        list(PREPEND c_api_args --c-api-prefix "${ARG_C_API_PREFIX}")
    endif()
    _vellum_mirror_windows_dumpbin()
    set(budget 60000)
    set_target_properties("${image}" PROPERTIES WINDOWS_EXPORT_ALL_SYMBOLS OFF)
    set(export_def "${CMAKE_CURRENT_BINARY_DIR}/${image}.def")
    set(script "${PROJECT_SOURCE_DIR}/tools/mirror/windows_exports.py")
    add_custom_command(TARGET "${image}" PRE_LINK
        COMMAND "${Python3_EXECUTABLE}" -I "${script}"
            --dumpbin "${VELLUM_DUMPBIN}" --library "${library_name}"
            --output "${export_def}" --budget ${budget} --reserve ${reserved}
            ${filter_args} ${c_api_args}
            --inputs "${inputs_file}" --report "${export_def}.report"
        COMMENT "Listing the exports of ${image}"
        VERBATIM)
    add_custom_command(TARGET "${image}" POST_BUILD
        COMMAND "${Python3_EXECUTABLE}" -I "${script}"
            --dumpbin "${VELLUM_DUMPBIN}" --budget ${budget} --check-dll "$<TARGET_FILE:${image}>"
        COMMENT "Counting the exports of ${image}"
        VERBATIM)
    target_link_options("${image}" PRIVATE "LINKER:/DEF:${export_def}")
    set_property(TARGET "${image}" APPEND PROPERTY LINK_DEPENDS "${script}")
endfunction()

function(_vellum_mirror_windows_archives out_var)
    set(archives)
    foreach(archive_target IN LISTS ARGN)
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
    set(${out_var} "${archives}" PARENT_SCOPE)
endfunction()

macro(_vellum_mirror_windows_dumpbin)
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
endmacro()

function(vellum_mirror_windows_export_def image library_name reserved)
    cmake_parse_arguments(PARSE_ARGV 3 ARG "" "C_API_PREFIX" "C_API_TARGETS")
    _vellum_mirror_windows_archives(archives ${ARG_UNPARSED_ARGUMENTS})
    set(c_api_args)
    foreach(c_api_target IN LISTS ARG_C_API_TARGETS)
        list(APPEND c_api_args --c-api-archive "$<TARGET_FILE:${c_api_target}>")
    endforeach()
    if(c_api_args)
        list(PREPEND c_api_args --c-api-prefix "${ARG_C_API_PREFIX}")
    endif()
    _vellum_mirror_windows_dumpbin()
    set(export_def "${CMAKE_CURRENT_BINARY_DIR}/${image}.def")
    add_custom_command(OUTPUT "${export_def}"
        COMMAND "${Python3_EXECUTABLE}" -I "${PROJECT_SOURCE_DIR}/tools/mirror/windows_exports.py"
            --dumpbin "${VELLUM_DUMPBIN}" --library "${library_name}"
            --output "${export_def}" --budget 65535 --reserve ${reserved}
            ${c_api_args} ${archives}
        DEPENDS ${ARG_UNPARSED_ARGUMENTS} "${PROJECT_SOURCE_DIR}/tools/mirror/windows_exports.py"
        COMMENT "Listing the exports of ${image}"
        VERBATIM)
    target_sources("${image}" PRIVATE "${export_def}")
endfunction()
