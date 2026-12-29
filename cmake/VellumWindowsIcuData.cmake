# Skia's text segmenter reads icudtl.dat from the directory of the running
# executable (SkIcuLoader). The locked archive ships it under build/share; a
# Windows build copies it beside the targets that run Skia text code, or those
# tests stop with "datafile missing" before drawing anything.
#
# vellum_windows_icu_data_stage(<skia-dir> <target-name> <anchor-target>)
# defines <target-name> (part of ALL) that copies the file next to <anchor-target>.
function(vellum_windows_icu_data_stage skia_dir target_name anchor_target)
    file(GLOB_RECURSE _vellum_icu_candidates "${skia_dir}/icudtl.dat")
    list(SORT _vellum_icu_candidates)
    if(NOT _vellum_icu_candidates)
        message(FATAL_ERROR
            "Vellum: the locked Skia archive under ${skia_dir} carries no icudtl.dat")
    endif()
    list(GET _vellum_icu_candidates 0 _vellum_icu_data)
    add_custom_target("${target_name}" ALL
        COMMAND "${CMAKE_COMMAND}" -E copy_if_different
                "${_vellum_icu_data}" "$<TARGET_FILE_DIR:${anchor_target}>/icudtl.dat"
        DEPENDS "${anchor_target}"
        COMMENT "Staging icudtl.dat beside ${anchor_target}"
        VERBATIM)
    # An installed SDK needs the file as much as the build tree does.
    include(GNUInstallDirs)
    install(FILES "${_vellum_icu_data}" DESTINATION "${CMAKE_INSTALL_BINDIR}")
endfunction()
