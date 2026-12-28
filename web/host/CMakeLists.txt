# The View tree and its browser host as one WebAssembly static library.
#
# VELLUM_SKIA_ARCHIVE names the wasm32 archive gpu-runtime/renderer-lock.json
# pins, or its wasm32-simd one with VELLUM_WEB_SKIA_SIMD. SDKs carry the first.
# Emscripten must be the release that archive was built with: the static library
# and its C++ runtime are linked together.

set(VELLUM_WEB_EMSCRIPTEN_VERSION 7.0.0)
if(NOT EMSCRIPTEN_VERSION VERSION_EQUAL VELLUM_WEB_EMSCRIPTEN_VERSION)
    message(FATAL_ERROR
        "Vellum: the locked wasm32 Skia archive needs Emscripten "
        "${VELLUM_WEB_EMSCRIPTEN_VERSION}, not ${EMSCRIPTEN_VERSION}")
endif()

include("${PROJECT_SOURCE_DIR}/gpu-runtime/cmake/GpuRuntimeRendererLock.cmake")
option(VELLUM_WEB_SKIA_SIMD "Use the SIMD Skia archive, for the raster benchmark" OFF)
set(_vellum_web_platform wasm32)
if(VELLUM_WEB_SKIA_SIMD)
    set(_vellum_web_platform wasm32-simd)
endif()
gpu_runtime_read_renderer_lock(PLATFORM ${_vellum_web_platform} PREFIX _vellum_web_skia)
if(NOT EXISTS "${VELLUM_SKIA_ARCHIVE}")
    message(FATAL_ERROR
        "Vellum: VELLUM_ENABLE_WEB_VIEW needs VELLUM_SKIA_ARCHIVE, a local copy of "
        "${_vellum_web_skia_URL}")
endif()
file(SHA256 "${VELLUM_SKIA_ARCHIVE}" _vellum_web_skia_actual)
if(NOT _vellum_web_skia_actual STREQUAL _vellum_web_skia_SHA256)
    message(FATAL_ERROR
        "Vellum: ${VELLUM_SKIA_ARCHIVE} is not the locked ${_vellum_web_platform} Skia archive; expected "
        "${_vellum_web_skia_SHA256}, got ${_vellum_web_skia_actual}")
endif()
set(_vellum_web_skia_dir "${CMAKE_CURRENT_BINARY_DIR}/skia-${_vellum_web_skia_SHA256}")
if(NOT EXISTS "${_vellum_web_skia_dir}/build/include")
    file(ARCHIVE_EXTRACT INPUT "${VELLUM_SKIA_ARCHIVE}" DESTINATION "${_vellum_web_skia_dir}")
endif()

# In link order: each archive may use the ones after it.
add_library(vellum-web-skia INTERFACE)
foreach(_archive IN ITEMS
        libsvg.a libskparagraph.a libskshaper.a libskresources.a libskunicode_icu.a
        libskunicode_core.a libskia.a)
    set(_path "${_vellum_web_skia_dir}/${_vellum_web_skia_ARCHIVE_ROOT}/${_archive}")
    file(SHA256 "${_path}" _actual)
    if(NOT _actual STREQUAL "${_vellum_web_skia_SHA256_${_archive}}")
        message(FATAL_ERROR "Vellum: ${_path} does not match the renderer lock")
    endif()
    target_link_libraries(vellum-web-skia INTERFACE
        "$<BUILD_INTERFACE:${_path}>" "$<INSTALL_INTERFACE:$<INSTALL_PREFIX>/lib/${_archive}>")
    list(APPEND _vellum_web_skia_archives "${_path}")
endforeach()
if(VELLUM_WEB_SKIA_SIMD)
    target_link_options(vellum-web-skia INTERFACE "-msimd128")
endif()
target_include_directories(vellum-web-skia SYSTEM INTERFACE
    "$<BUILD_INTERFACE:${_vellum_web_skia_dir}/build/include>" "$<INSTALL_INTERFACE:include/skia>")
# The archive is built with is_trivial_abi. Without the same setting here,
# every sk_sp passed to Skia links to a trapping stub.
target_compile_definitions(vellum-web-skia INTERFACE
    SK_GANESH SK_GL "SK_TRIVIAL_ABI=[[clang::trivial_abi]]")

include(FetchContent)
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
# Both at the commits the framework closures pin, and choc with the mirror's
# patches to its JSON parser, which limit how deep a document nests. A server
# that goes silent for a minute fails the download.
FetchContent_Declare(choc
    GIT_REPOSITORY https://github.com/danielraffel/choc.git
    GIT_TAG b586f33d1c9e8bee98c2b420a5b20bf525c3c7be
    GIT_CONFIG http.lowSpeedLimit=1 http.lowSpeedTime=60
    PATCH_COMMAND "${Python3_EXECUTABLE}" -B "${CMAKE_CURRENT_SOURCE_DIR}/cmake/patch_choc.py" <SOURCE_DIR>
    SOURCE_SUBDIR headers-only)
FetchContent_Declare(yoga
    GIT_REPOSITORY https://github.com/facebook/yoga.git
    GIT_TAG 042f5013152eb81c1552dec945b88f7b95ca350f
    GIT_CONFIG http.lowSpeedLimit=1 http.lowSpeedTime=60
    SOURCE_SUBDIR yoga
    EXCLUDE_FROM_ALL)
FetchContent_MakeAvailable(choc yoga)
target_compile_options(yogacore PRIVATE $<$<COMPILE_LANGUAGE:CXX>:-frtti>
    $<$<COMPILE_LANGUAGE:CXX>:-fexceptions>)
# Yoga installs its headers at an absolute path, and no public header needs them.
set_target_properties(yogacore PROPERTIES INTERFACE_INCLUDE_DIRECTORIES "$<BUILD_INTERFACE:${yoga_SOURCE_DIR}>")

set(_vellum_web_framework "${PROJECT_SOURCE_DIR}/framework")
include("${_vellum_web_framework}/tools/cmake/PulpEmbedData.cmake")
# A page has no system fonts to fall back on: these are the whole font stack.
set(_vellum_web_fonts Inter-Regular JetBrainsMono-Regular
    Jost-Regular Jost-Medium Jost-SemiBold Jost-Bold)
list(TRANSFORM _vellum_web_fonts PREPEND "${_vellum_web_framework}/external/fonts/")
list(TRANSFORM _vellum_web_fonts APPEND ".ttf")
pulp_add_binary_data(pulp-bundled-fonts
    SOURCES ${_vellum_web_fonts}
    NAMESPACE pulp_bundled_fonts)
set_target_properties(pulp-bundled-fonts PROPERTIES OUTPUT_NAME vellum_bundled_fonts)

# Sources under framework/core that need no thread, socket, script engine or
# Dawn device. The whole-archive link in tests/ fails when one of them starts
# to need a source that is not listed.
set(_vellum_web_view_sources
    canvas/src/attributed_string.cpp
    canvas/src/bidi.cpp
    canvas/src/box_shadow_cache.cpp
    canvas/src/bundled_font_blobs.cpp
    canvas/src/bundled_fonts.cpp
    canvas/src/color.cpp
    canvas/src/css_weight_font_manager.cpp
    canvas/src/emoji_segmenter.cpp
    canvas/src/font_flight_recorder.cpp
    canvas/src/font_options.cpp
    canvas/src/font_registry_stubs.cpp
    canvas/src/font_resolver.cpp
    canvas/src/font_scope.cpp
    canvas/src/font_tables.cpp
    canvas/src/font_weight_match.cpp
    canvas/src/image_codecs_gif.cpp
    canvas/src/image_codecs_tiff.cpp
    canvas/src/image_file_cache.cpp
    canvas/src/lottie_animation.cpp
    canvas/src/msdf_atlas.cpp
    canvas/src/named_shader_effects.cpp
    canvas/src/noto_color_emoji_stub.cpp
    canvas/src/path.cpp
    canvas/src/path_to_sdf.cpp
    canvas/src/recording_canvas.cpp
    canvas/src/resource_counters.cpp
    canvas/src/scene.cpp
    canvas/src/sdf_atlas.cpp
    canvas/src/sdf_atlas_cache.cpp
    canvas/src/skia_canvas.cpp
    canvas/src/skia_canvas_box_shadow.cpp
    canvas/src/skia_canvas_filter.cpp
    canvas/src/skia_canvas_fonts.cpp
    canvas/src/skia_canvas_gradients.cpp
    canvas/src/skia_canvas_mask.cpp
    canvas/src/skia_canvas_opacity.cpp
    canvas/src/skia_canvas_path.cpp
    canvas/src/skia_canvas_shaders.cpp
    canvas/src/skia_canvas_text.cpp
    canvas/src/skia_paragraph_cache.cpp
    canvas/src/svg.cpp
    canvas/src/svg_dom_cache.cpp
    canvas/src/text_font_context.cpp
    canvas/src/text_layout.cpp
    canvas/src/text_run_planner.cpp
    canvas/src/text_shaper.cpp
    dataplane/src/value_channel_telemetry.cpp
    dataplane/src/value_source.cpp
    events/src/event_loop.cpp
    events/src/main_thread_dispatcher.cpp
    platform/src/clipboard_common.cpp
    runtime/src/high_resolution_timer.cpp
    runtime/src/identity.cpp
    runtime/src/runtime.cpp
    runtime/src/scoped_no_alloc.cpp
    runtime/src/sha256.cpp
    runtime/src/trace.cpp
    state/src/state_migration.cpp
    state/src/store.cpp
    view/src/accessibility.cpp
    view/src/accessibility_tree.cpp
    view/src/appearance_tracker.cpp
    view/src/asset_manager.cpp
    view/src/border_style.cpp
    view/src/buttons.cpp
    view/src/caret.cpp
    view/src/context_menu.cpp
    view/src/continuous_frames.cpp
    view/src/control_painters.cpp
    view/src/css_gradient.cpp
    view/src/drag_drop.cpp
    view/src/frame_clock.cpp
    view/src/gesture.cpp
    view/src/gpu_surface_observer.cpp
    view/src/grid_layout.cpp
    view/src/host_frame_pump.cpp
    view/src/hover_cursor.cpp
    view/src/image_cache.cpp
    view/src/inspector_facts.cpp
    view/src/knob_sprite_paint.cpp
    view/src/layout_snapshot.cpp
    view/src/motion.cpp
    view/src/motion_cost.cpp
    view/src/motion_geometry.cpp
    view/src/motion_preferences.cpp
    view/src/native_view_host.cpp
    view/src/overlay_dismissal.cpp
    view/src/plugin_key_routing.cpp
    view/src/pointer_dispatch.cpp
    view/src/press_reach.cpp
    view/src/repaint_damage.cpp
    view/src/screenshot_compare.cpp
    view/src/screenshot_skia.cpp
    view/src/screenshot_stub.cpp
    view/src/script_event_dispatch.cpp
    view/src/selectable_text.cpp
    view/src/slider_core.cpp
    view/src/svg_fragment.cpp
    view/src/svg_path_widget.cpp
    view/src/text_edit_model.cpp
    view/src/text_editor.cpp
    view/src/text_editor_clipboard.cpp
    view/src/text_editor_ime.cpp
    view/src/text_editor_paint.cpp
    view/src/text_line_metrics.cpp
    view/src/theme.cpp
    view/src/theme_contrast.cpp
    view/src/theme_presets.cpp
    view/src/ui_components.cpp
    view/src/value_source_binding.cpp
    view/src/view.cpp
    view/src/view_lifecycle.cpp
    view/src/view_paint.cpp
    view/src/w3c_tokens.cpp
    view/src/widget_schema.cpp
    view/src/widget_skin_derive.cpp
    view/src/widgets.cpp
    view/src/widgets/label.cpp
    view/src/widgets/svg_line.cpp
    view/src/widgets/svg_rect.cpp
    view/src/widgets/visualizers.cpp
    view/src/window_host_stub.cpp
    view/src/yoga_layout.cpp
    view/src/yoga_measurement_internal.cpp
)
list(TRANSFORM _vellum_web_view_sources PREPEND "${_vellum_web_framework}/core/")
# SkFontMgr's type information is not exported by the archive.
set_source_files_properties("${_vellum_web_framework}/core/canvas/src/css_weight_font_manager.cpp"
    PROPERTIES COMPILE_OPTIONS "-fno-rtti")
# With -fexceptions, a call that can throw past a local with a destructor goes through
# JavaScript, and nearly all of an editor's are in these two files. They catch nothing, and
# record_scene is their only function that runs a caller's code. An allocation failure thrown
# past the others skips their destructors. set_filter can also pass on an error from a
# malformed color, but it has no local to clean up.
set_source_files_properties("${_vellum_web_framework}/core/canvas/src/skia_canvas.cpp"
    PROPERTIES COMPILE_OPTIONS
    "-sEXCEPTION_CATCHING_ALLOWED=_ZN6vellum6canvas10SkiaCanvas12record_sceneEffRKNSt3__28functionIFvRNS0_6CanvasEEEE")
set_source_files_properties("${_vellum_web_framework}/core/canvas/src/font_resolver.cpp"
    PROPERTIES COMPILE_OPTIONS "-fignore-exceptions")

add_library(vellum-web-view STATIC
    ${_vellum_web_view_sources}
    src/clipboard_web.cpp
    src/input_router.cpp
    src/input_web.cpp
    src/render_loop_web.cpp
    src/skia_surface_web.cpp
    src/window_host_web.cpp
)
foreach(_unit IN ITEMS platform runtime events simd state dataplane canvas render view)
    target_include_directories(vellum-web-view PUBLIC
        "$<BUILD_INTERFACE:${_vellum_web_framework}/core/${_unit}/include>")
endforeach()
target_include_directories(vellum-web-view PUBLIC
    "$<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>" "$<INSTALL_INTERFACE:include>")
target_include_directories(vellum-web-view PRIVATE
    "${_vellum_web_framework}/core/render/src"
    "${_vellum_web_framework}/external/nanosvg")
# Public: the task dispatcher's header reads it.
target_include_directories(vellum-web-view SYSTEM PUBLIC "$<BUILD_INTERFACE:${choc_SOURCE_DIR}>")
target_compile_features(vellum-web-view PUBLIC cxx_std_20)
# Framework sources test both spellings of the Skia switch. A public Pulp name
# must be read by a shipped header and listed in install_core.py's
# WEB_VIEW_DEFINITIONS, or the installer refuses the SDK.
target_compile_definitions(vellum-web-view
    PUBLIC PULP_HAS_SKIA=1 VELLUM_HAS_SKIA=1
    PRIVATE PULP_HAS_TEXT_SHAPING=1 PULP_HAS_YOGA=1 PULP_ENABLE_JS=0 PULP_VIEW_HAS_RENDER_LOOP=1)
target_link_libraries(vellum-web-view PUBLIC
    vellum-value pulp-bundled-fonts yogacore vellum-web-skia)
# WebGL2 for every consumer. Browsers refuse uploads from a growable buffer,
# which Emscripten otherwise uses when memory may grow.
target_link_options(vellum-web-view INTERFACE
    "-sMIN_WEBGL_VERSION=2" "-sMAX_WEBGL_VERSION=2" "-sGROWABLE_ARRAYBUFFERS=0")
# Emscripten aborts at a throw unless every file that catches is compiled with
# this, and the link has it too. -fwasm-exceptions needs a Skia built for it: the PNG,
# JPEG and FreeType code in this archive calls Emscripten's own longjmp, which emcc
# refuses to link with that flag. In a trial that forced the link, a corrupt PNG
# killed the module.
target_compile_options(vellum-web-view PUBLIC $<$<COMPILE_LANGUAGE:CXX>:-fexceptions>)
target_link_options(vellum-web-view INTERFACE "-fexceptions")
set_target_properties(vellum-web-view PROPERTIES OUTPUT_NAME vellum_web_view)

include(cmake/InstallWebView.cmake)
# As an SDK's consumer has them.
add_library(Vellum::WebView ALIAS vellum-web-view)
include(cmake/VellumWebViewEditor.cmake)

if(VELLUM_BUILD_TESTS)
    add_subdirectory(tests)
endif()
