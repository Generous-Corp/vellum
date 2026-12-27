# Android-only link rules for the Skia/Dawn provider.
function(vellum_android_provider_link_rules target)
    if(NOT ANDROID)
        return()
    endif()
    set(_vellum_provider_version_script
        "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/skia_dawn_provider.android.version")
    target_link_options("${target}" PRIVATE
        "LINKER:--version-script=${_vellum_provider_version_script}")
    set_property(TARGET "${target}" APPEND PROPERTY LINK_DEPENDS
        "${_vellum_provider_version_script}")
endfunction()
