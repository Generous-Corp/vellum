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

function(vellum_mirror_windows_provider_export_def image library_name reserved)
    get_property(collected GLOBAL PROPERTY VELLUM_PROVIDER_EXPORT_TARGETS)
    if(collected)
        list(REMOVE_DUPLICATES collected)
        vellum_mirror_windows_export_def("${image}" "${library_name}" "${reserved}" ${collected})
    endif()
endfunction()

function(vellum_mirror_windows_export_def image library_name reserved)
    set(archives)
    foreach(archive_target IN LISTS ARGN)
        get_target_property(archive_type "${archive_target}" TYPE)
        if(archive_type STREQUAL "STATIC_LIBRARY")
            list(APPEND archives "$<TARGET_FILE:${archive_target}>")
        endif()
    endforeach()
    get_filename_component(linker_dir "${CMAKE_LINKER}" DIRECTORY)
    find_program(VELLUM_DUMPBIN dumpbin HINTS "${linker_dir}" REQUIRED)
    set(export_def "${CMAKE_CURRENT_BINARY_DIR}/${image}.def")
    add_custom_command(OUTPUT "${export_def}"
        COMMAND "${Python3_EXECUTABLE}" -I "${PROJECT_SOURCE_DIR}/tools/mirror/windows_exports.py"
            --dumpbin "${VELLUM_DUMPBIN}" --library "${library_name}"
            --output "${export_def}" --reserve ${reserved} ${archives}
        DEPENDS ${ARGN} "${PROJECT_SOURCE_DIR}/tools/mirror/windows_exports.py"
        COMMENT "Listing the exports of ${image}"
        VERBATIM)
    target_sources("${image}" PRIVATE "${export_def}")
endfunction()
