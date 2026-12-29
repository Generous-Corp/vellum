# The web/view/ folder of an SDK: `cmake --install <build> --component web-view`.
# WEB_VIEW_REQUIRED in scripts/install_core.py names each archive and CMake file.

set(_vellum_web_install COMPONENT web-view EXCLUDE_FROM_ALL)
set_target_properties(vellum-web-view PROPERTIES EXPORT_NAME WebView)
set_target_properties(vellum-web-skia PROPERTIES EXPORT_NAME WebSkia)
set_target_properties(pulp-bundled-fonts PROPERTIES EXPORT_NAME WebFonts)
set_target_properties(yogacore PROPERTIES EXPORT_NAME WebYoga)

install(TARGETS vellum-web-view vellum-web-skia vellum-value pulp-bundled-fonts yogacore
    EXPORT VellumWebViewTargets
    ARCHIVE DESTINATION lib ${_vellum_web_install})
install(FILES ${_vellum_web_skia_archives} DESTINATION lib ${_vellum_web_install})
install(EXPORT VellumWebViewTargets NAMESPACE Vellum::
    DESTINATION lib/cmake/VellumWebView ${_vellum_web_install})
configure_file(cmake/VellumWebViewConfig.cmake.in
    "${CMAKE_CURRENT_BINARY_DIR}/VellumWebViewConfig.cmake" @ONLY)
install(FILES "${CMAKE_CURRENT_BINARY_DIR}/VellumWebViewConfig.cmake" cmake/VellumWebViewEditor.cmake
    DESTINATION lib/cmake/VellumWebView ${_vellum_web_install})

# EXCLUDED_HEADERS in scripts/build_web_payload.py names each header left out,
# and says why.
foreach(_unit IN ITEMS platform runtime events simd state dataplane canvas render view)
    install(DIRECTORY "${_vellum_web_framework}/core/${_unit}/include/vellum"
        DESTINATION include ${_vellum_web_install}
        FILES_MATCHING PATTERN "*.hpp"
        REGEX "/dataplane/value_channel_json\\.hpp$" EXCLUDE
        REGEX "/state/param_json\\.hpp$" EXCLUDE
        REGEX "/view/(hot_reload|js_engine|js_engine_recommend|parameter_binding|script_engine)\\.hpp$" EXCLUDE
        REGEX "/view/(scripted_ui|value_channel_json|widget_bridge)\\.hpp$" EXCLUDE
        REGEX "/render/bench/perf_counters\\.hpp$" EXCLUDE
        REGEX "/render/gpu_(compute|diagnostics|pass|proc_installer|render_time)\\.hpp$" EXCLUDE
        REGEX "/render/(gpu_start|gpu_startup_report|gpu_surface|headless_surface|skia_surface)\\.hpp$" EXCLUDE)
endforeach()
install(DIRECTORY include/vellum
    DESTINATION include ${_vellum_web_install} FILES_MATCHING PATTERN "*.hpp")
install(DIRECTORY "${PROJECT_SOURCE_DIR}/foundation/include/vellum/value"
    DESTINATION include/vellum ${_vellum_web_install} FILES_MATCHING PATTERN "*.hpp")
# Skia's public headers, whose color space header needs skcms, and choc's queue.
foreach(_folder IN ITEMS include modules/skcms)
    install(DIRECTORY "${_vellum_web_skia_dir}/build/include/${_folder}/"
        DESTINATION include/skia/${_folder} ${_vellum_web_install}
        FILES_MATCHING PATTERN "*.h" PATTERN "vulkan" EXCLUDE)
endforeach()
install(FILES
    "${choc_SOURCE_DIR}/choc/containers/choc_FIFOReadWritePosition.h"
    "${choc_SOURCE_DIR}/choc/containers/choc_SingleReaderSingleWriterFIFO.h"
    DESTINATION include/choc/containers ${_vellum_web_install})
