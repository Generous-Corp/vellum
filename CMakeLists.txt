cmake_minimum_required(VERSION 3.24)

project(Vellum
    VERSION 0.2.18
    DESCRIPTION "Experimental audio-free native application kernel"
    LANGUAGES CXX)

if(APPLE)
    enable_language(OBJCXX)
endif()

# The locked Skia and Dawn archives are built against the static MSVC runtime
# (/MT), as Pulp builds everything that links them. A target on /MD fails to
# link them (LNK2038), so the Windows build takes the static runtime unless the
# caller names one. The default is a normal variable, so it covers only this
# directory and its subdirectories and never the targets of a parent project
# that adds Vellum with add_subdirectory().
include(cmake/VellumMsvcRuntime.cmake)

# MSVC otherwise reads sources and writes string literals in the machine's code
# page, where a character such as U+65E5 has no encoding and becomes '?'.
# Every other compiler Vellum uses already takes both as UTF-8.
add_compile_options("$<$<AND:$<COMPILE_LANGUAGE:C,CXX>,$<CXX_COMPILER_ID:MSVC>>:/utf-8>")

# Executables and DLLs share one directory on Windows (no rpath there).
include(cmake/VellumWindowsRuntimeLayout.cmake)

include(CTest)
include(GNUInstallDirs)
include(CMakePackageConfigHelpers)

option(VELLUM_BUILD_TESTS "Build Vellum unit and smoke tests" ${BUILD_TESTING})
option(VELLUM_BUILD_SMOKE_NATIVE "Build the macOS native smoke application" ON)
option(VELLUM_ENABLE_GRAPHICS "Build the initial platform graphics backend" ON)
option(VELLUM_ENABLE_GPU "Build the pinned Skia Graphite + Dawn GPU backend when its artifact is available" ON)
option(VELLUM_REQUIRE_GPU "Fail configure unless the requested Skia/Dawn GPU backend is available" OFF)
option(VELLUM_ENABLE_AUTHORING "Build the native JavaScript/TypeScript application host" ON)
option(VELLUM_ENABLE_WEB "Build the experimental browser/Wasm proof" OFF)
option(VELLUM_ENABLE_WEB_VIEW
    "Build the View tree for browsers (needs VELLUM_ENABLE_WEB and the locked wasm32 Skia archive)" OFF)
option(VELLUM_ENABLE_MIRROR
    "Package the landed mirror's units (needs the locked Skia/Dawn archive)" OFF)
option(VELLUM_ENABLE_V8
    "Compile the mirror's view-script unit with the sealed V8 provider and install libv8 (needs VELLUM_ENABLE_MIRROR)" OFF)
option(VELLUM_ENABLE_DRACO
    "Compile the mirror's render-2d decoder with the pinned Draco library so decode_draco decodes (needs VELLUM_ENABLE_MIRROR)" OFF)
option(VELLUM_INSTALL_THREEJS
    "Install the pinned Three.js runtime payload for native scripted consumers" ON)
if(VELLUM_INSTALL_THREEJS)
    set(VELLUM_THREEJS_PACKAGE_ROOT "${CMAKE_INSTALL_DATADIR}/vellum/threejs")
else()
    set(VELLUM_THREEJS_PACKAGE_ROOT "")
endif()
set(VELLUM_V8_ARCHIVE "" CACHE FILEPATH
    "Local copy of the pinned sealed V8 archive; digest-checked like a download")
option(VELLUM_ENABLE_ADDRESS_SANITIZER
    "Instrument Vellum targets with AddressSanitizer" OFF)
option(VELLUM_ENABLE_TRACING
    "Compile development-only native Perfetto tracing into the mirrored framework units (needs VELLUM_ENABLE_MIRROR; never ship enabled)" OFF)
option(VELLUM_ENABLE_DEV_HOOKS
    "Compile the environment switches for debugging the mirrored framework units (needs VELLUM_ENABLE_MIRROR; never ship enabled)" OFF)
option(VELLUM_ENABLE_RMLUI
    "Build the optional RmlUi module (rmlui/; fetches its pinned RmlUi source)" OFF)
set(VELLUM_PULP_CENSUS_LIBRARIES "" CACHE STRING
    "Static libraries of a Pulp build (a list); the install census then requires that no installed dylib exports a name they define")
set(VELLUM_AUTHORING_TEST_BUNDLE "" CACHE FILEPATH
    "Optional @vellum/ui classic-script bundle for the real JavaScriptCore integration test")
set(VELLUM_PHASE3_TEST_BUNDLE "" CACHE FILEPATH
    "Optional unchanged Phase 3 classic-script bundle for the cross-runtime fixture test")

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

if(VELLUM_ENABLE_ADDRESS_SANITIZER)
    if(NOT CMAKE_CXX_COMPILER_ID MATCHES "^(AppleClang|Clang)$")
        message(FATAL_ERROR
            "VELLUM_ENABLE_ADDRESS_SANITIZER requires AppleClang or Clang")
    endif()
    add_compile_options(-fsanitize=address -fno-omit-frame-pointer)
    add_link_options(-fsanitize=address)
endif()

set(VELLUM_PACKAGE_LINUX_CXX_RUNTIME OFF)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    include(cmake/VellumElfUniqueSymbols.cmake)
    include(cmake/VellumLinuxCxxRuntime.cmake)
endif()

# The minimum macOS every Vellum binary declares. It is 13.3, not the 13.0 the
# locked Dawn archive's objects need, because the mirrored runtime formats
# floating-point values with std::format, and libc++.dylib exports the
# floating-point std::to_chars it binds to only from macOS 13.3. A lower
# target loads on 13.0-13.2 only to fail with "Symbol not found";
# tools/mirror/check_libcxx_availability.py checks the built libraries.
set(VELLUM_MACOS_DEPLOYMENT_TARGET "13.3")

# Set the deployment target before creating any Vellum target so static
# objects later linked into the GPU application cannot silently raise the
# finished binary's minimum OS.
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND VELLUM_ENABLE_GPU AND
   (VELLUM_SKIA_ARCHIVE OR VELLUM_SKIA_DIR) AND
   NOT CMAKE_OSX_DEPLOYMENT_TARGET)
    set(CMAKE_OSX_DEPLOYMENT_TARGET "${VELLUM_MACOS_DEPLOYMENT_TARGET}" CACHE STRING
        "Minimum macOS version for the locked Vellum GPU artifact" FORCE)
endif()

# The minimum iOS of an SDK: libc++ makes the floating-point std::to_chars and
# std::format the runtime uses available from 16.3. Without a value here Xcode
# compiles for the newest iOS its SDK knows.
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    set(VELLUM_IOS_DEPLOYMENT_TARGET "16.3")
    if(NOT CMAKE_OSX_DEPLOYMENT_TARGET)
        set(CMAKE_OSX_DEPLOYMENT_TARGET "${VELLUM_IOS_DEPLOYMENT_TARGET}" CACHE STRING
            "Minimum iOS version for the Vellum libraries" FORCE)
    elseif(CMAKE_OSX_DEPLOYMENT_TARGET VERSION_LESS VELLUM_IOS_DEPLOYMENT_TARGET)
        message(FATAL_ERROR "Vellum: iOS ${VELLUM_IOS_DEPLOYMENT_TARGET} is the oldest supported version; "
            "CMAKE_OSX_DEPLOYMENT_TARGET is ${CMAKE_OSX_DEPLOYMENT_TARGET}")
    endif()
endif()

include(cmake/VellumThreeJsPayload.cmake)
include(cmake/VellumTracing.cmake)
include(cmake/VellumDraco.cmake)
add_subdirectory(foundation)
add_subdirectory(runtime)
add_subdirectory(components)
add_subdirectory(framework/core/timeline_editor)

if(VELLUM_ENABLE_GPU)
    include(cmake/VellumSkiaDawn.cmake)
endif()

# The GPU device layer shared by GPU audio and rendering is a self-contained
# project that depends on nothing else in Vellum; it is also built on its own
# with `cmake -S gpu-runtime`. Its renderer-lock.json is the Skia/Dawn pin
# VellumSkiaDawn.cmake reads, and its device library builds against the same
# extracted archive. Vellum's host owns Dawn's proc table, so the device
# library has no native default here: the embedding executable bootstraps it.
set(GPU_RUNTIME_BUILD_TESTS ${VELLUM_BUILD_TESTS})
set(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS ON)
set(GPU_RUNTIME_BUILD_PROVIDER OFF)
if(VELLUM_HAS_SKIA_DAWN)
    set(GPU_RUNTIME_SKIA_DIR "${VELLUM_SKIA_DIR}")
    set(GPU_RUNTIME_REQUIRE_DEVICE ON)
    set(GPU_RUNTIME_BUILD_PROVIDER ON)
endif()
add_subdirectory(gpu-runtime)

set(VELLUM_PACKAGE_HAS_MIRROR OFF)
if(VELLUM_ENABLE_V8 AND NOT VELLUM_ENABLE_MIRROR)
    message(FATAL_ERROR "Vellum: VELLUM_ENABLE_V8 compiles the mirror's view-script unit; "
        "it needs VELLUM_ENABLE_MIRROR=ON")
endif()
if(VELLUM_ENABLE_MIRROR)
    include(tools/mirror/VellumMirror.cmake)
endif()

if(VELLUM_ENABLE_GRAPHICS)
    add_subdirectory(graphics)
    # The graphics tests are the only coverage of the GPU renderer's cache and
    # damage paths. A configure that builds the GPU backend with tests on but
    # registers none of them would otherwise pass every lane silently.
    if(VELLUM_BUILD_TESTS AND TARGET vellum-gpu)
        set(_vellum_graphics_tests
                vellum-layer-cache-gpu-test vellum-render-cache-gpu-test
                vellum-device-recovery-gpu-test vellum-partial-present-test
                vellum-scene-capture-harness-test)
        if(APPLE)
            # Objective-C++ against QuartzCore; graphics/tests defines it only on Apple.
            list(APPEND _vellum_graphics_tests vellum-frame-debug-test)
        endif()
        foreach(_vellum_graphics_test IN LISTS _vellum_graphics_tests)
            if(NOT TARGET ${_vellum_graphics_test})
                message(FATAL_ERROR
                    "Vellum: VELLUM_BUILD_TESTS is on and the GPU backend is built, "
                    "but graphics/tests did not define ${_vellum_graphics_test}")
            endif()
        endforeach()
    endif()
endif()

if(VELLUM_ENABLE_WEB)
    if(NOT EMSCRIPTEN)
        message(FATAL_ERROR "VELLUM_ENABLE_WEB requires the Emscripten toolchain")
    endif()
    if(NOT VELLUM_ENABLE_GRAPHICS)
        message(FATAL_ERROR "VELLUM_ENABLE_WEB requires VELLUM_ENABLE_GRAPHICS")
    endif()
    add_subdirectory(web)
    if(VELLUM_ENABLE_WEB_VIEW)
        add_subdirectory(web/host)
    endif()
elseif(VELLUM_ENABLE_WEB_VIEW)
    message(FATAL_ERROR "VELLUM_ENABLE_WEB_VIEW requires VELLUM_ENABLE_WEB")
endif()

# The architecture this configure builds for: the one selected explicitly, or
# the compiler's default when none was.
set(VELLUM_TARGET_ARCHITECTURE "${CMAKE_OSX_ARCHITECTURES}")
if(NOT VELLUM_TARGET_ARCHITECTURE)
    set(VELLUM_TARGET_ARCHITECTURE "${CMAKE_SYSTEM_PROCESSOR}")
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND VELLUM_ENABLE_GRAPHICS AND VELLUM_ENABLE_AUTHORING)
    add_subdirectory(authoring)
endif()

if(VELLUM_BUILD_SMOKE_NATIVE)
    if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND VELLUM_ENABLE_GRAPHICS)
        add_subdirectory(apps/smoke-native)
    else()
        message(STATUS
            "Vellum: smoke-native is currently a macOS retained-canvas proof; skipping")
    endif()
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET vellum-gpu)
    if(TARGET vellum-authoring)
        add_subdirectory(apps/app-host)
    endif()

    add_subdirectory(apps/gpu-native)
endif()

if(CMAKE_SYSTEM_NAME MATCHES "^(Darwin|Linux|Windows)$" AND TARGET vellum-gpu)
    add_subdirectory(apps/gpu-adapter-probe)
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET vellum-gpu AND TARGET vellum-authoring)
    add_subdirectory(bindings/c)
endif()
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND VELLUM_BUILD_TESTS)
    add_subdirectory(packages/vellum-swift)
endif()

# The RmlUi module is a self-contained project; it is also built on its own
# with `cmake -S rmlui`. Add it after the Vellum targets so its optional
# VellumRenderer and PluginView bridges can link their Vellum units.
if(VELLUM_ENABLE_RMLUI)
    add_subdirectory(rmlui)
endif()

if(VELLUM_BUILD_TESTS)
    enable_testing()
    # The non-mirror Windows profile still exercises the native popup backend.
    if(WIN32 AND NOT VELLUM_PACKAGE_HAS_MIRROR)
        add_executable(vellum-framework-windows-popup-window-test
            tools/framework-tests/windows_popup_window_test.cpp
            framework/core/platform/platform/win/popup_window_win.cpp
            framework/core/platform/src/popup_window.cpp
            framework/core/platform/src/main_thread_host.cpp
            framework/core/platform/src/main_thread_win32.cpp)
        target_include_directories(vellum-framework-windows-popup-window-test PRIVATE
            framework/core/platform/include tools/framework-tests)
        target_compile_features(vellum-framework-windows-popup-window-test PRIVATE cxx_std_20)
        target_link_libraries(vellum-framework-windows-popup-window-test PRIVATE comctl32)
        add_test(NAME vellum.framework.windows-popup-window
            COMMAND vellum-framework-windows-popup-window-test)
        set_tests_properties(vellum.framework.windows-popup-window PROPERTIES
            LABELS framework RESOURCE_LOCK windows-desktop TIMEOUT 60)
    endif()
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)

    add_subdirectory(tools/gpu-diagnostics)

    add_executable(vellum-foundation-test
        foundation/tests/foundation_test.cpp)
    target_link_libraries(vellum-foundation-test PRIVATE Vellum::Foundation)
    add_test(NAME vellum.foundation COMMAND vellum-foundation-test)
    find_program(VELLUM_NODE_EXECUTABLE NAMES node)
    if(VELLUM_NODE_EXECUTABLE)
        add_test(NAME vellum.limits-drift
            COMMAND "${VELLUM_NODE_EXECUTABLE}" --test
                "${CMAKE_CURRENT_SOURCE_DIR}/tools/limits/test/limits.test.mjs")
        add_test(NAME vellum.web.vector-canvas-builder
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/web/tests/vector_canvas_builder_test.mjs")
        add_test(NAME vellum.web.editor-gesture
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/web/tests/editor_gesture_test.mjs")
        add_test(NAME vellum.web.superconvolver-view-layout
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/web/tests/superconvolver_view_test.mjs")
        add_test(NAME vellum.web.superconvolver-field
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/web/tests/superconvolver_field_test.mjs")
        add_test(NAME vellum.web.backdrop-backend
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/web/tests/backdrop_backend_test.mjs")
        add_test(NAME vellum.web.backend-capability
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/web/tests/backend_capability_test.mjs")
        add_test(NAME vellum.web.perceptual-gate
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/web/tests/perceptual_gate_test.mjs")
        add_test(NAME vellum.feature-versions-drift
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/tools/versions/generate_feature_versions.mjs" --check)
        # Inert until the shared limits header and its generated copies exist.
        if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/graphics/include/vellum/graphics/limits.hpp")
            add_test(NAME vellum.limits-production-drift
                COMMAND "${VELLUM_NODE_EXECUTABLE}"
                    "${CMAKE_CURRENT_SOURCE_DIR}/tools/limits/generate_limits.mjs" --check
                    --header "${CMAKE_CURRENT_SOURCE_DIR}/graphics/include/vellum/graphics/limits.hpp"
                    --label graphics/include/vellum/graphics/limits.hpp
                    --out "${CMAKE_CURRENT_SOURCE_DIR}/packages/vellum-design-ir/src/limits.generated.js"
                    --out "${CMAKE_CURRENT_SOURCE_DIR}/packages/vellum-ui/src/limits.generated.js")
        endif()
    endif()

    add_executable(vellum-value-param-model-test
        foundation/tests/value/param_model_test.cpp)
    target_link_libraries(vellum-value-param-model-test PRIVATE Vellum::Value)
    add_test(NAME vellum.value.param-model COMMAND vellum-value-param-model-test)

    add_executable(vellum-value-param-metadata-test
        foundation/tests/value/param_metadata_test.cpp)
    target_link_libraries(vellum-value-param-metadata-test PRIVATE Vellum::Value)
    add_test(NAME vellum.value.param-metadata COMMAND vellum-value-param-metadata-test)

    find_package(Threads REQUIRED)
    add_executable(vellum-value-feed-test
        foundation/tests/value/value_feed_test.cpp)
    target_link_libraries(vellum-value-feed-test PRIVATE Vellum::Value Threads::Threads)
    add_test(NAME vellum.value.feed COMMAND vellum-value-feed-test)

    add_executable(vellum-runtime-test
        runtime/tests/kernel_test.cpp)
    target_include_directories(vellum-runtime-test PRIVATE
        framework/core/runtime/include)
    target_link_libraries(vellum-runtime-test PRIVATE Vellum::Runtime)
    add_test(NAME vellum.runtime COMMAND vellum-runtime-test)

    # Header-only UTF-8 sanitizer used before text shaping. It has no renderer
    # dependency, so its malformed-input coverage runs in every configuration.
    add_executable(vellum-utf8-text-test
        graphics/tests/utf8_text_test.cpp)
    target_compile_features(vellum-utf8-text-test PRIVATE cxx_std_20)
    add_test(NAME vellum.utf8-text COMMAND vellum-utf8-text-test)

    if(TARGET vellum-gpu)
        add_executable(vellum-dawn-bootstrap-test
            graphics/tests/dawn_bootstrap_test.cpp)
        target_link_libraries(vellum-dawn-bootstrap-test PRIVATE Vellum::Gpu)
        add_test(NAME vellum.dawn-bootstrap COMMAND vellum-dawn-bootstrap-test)
        add_test(NAME vellum.dawn-bootstrap-source-audit
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/graphics/tests/test_dawn_bootstrap_source.py")
    endif()

    if(TARGET vellum-graphics)
        add_executable(vellum-capture-stats-test
            graphics/tests/capture_stats_test.cpp)
        target_link_libraries(vellum-capture-stats-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.capture-stats COMMAND vellum-capture-stats-test)

        add_executable(vellum-paint-command-test
            graphics/tests/paint_command_test.cpp)
        target_link_libraries(vellum-paint-command-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.paint-command COMMAND vellum-paint-command-test)
        add_executable(vellum-hit-test-test
            graphics/tests/hit_test_test.cpp)
        target_link_libraries(vellum-hit-test-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.hit-test COMMAND vellum-hit-test-test)

        add_executable(vellum-pointer-router-test
            graphics/tests/pointer_router_test.cpp)
        target_link_libraries(vellum-pointer-router-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.pointer-router COMMAND vellum-pointer-router-test)

        add_executable(vellum-image-node-test
            graphics/tests/image_node_test.cpp)
        target_link_libraries(vellum-image-node-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.image-node COMMAND vellum-image-node-test)

        add_executable(vellum-image-decode-queue-test
            graphics/tests/image_decode_queue_test.cpp)
        target_link_libraries(vellum-image-decode-queue-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.image-decode-queue COMMAND vellum-image-decode-queue-test)

        add_executable(vellum-grouping-test
            graphics/tests/grouping_test.cpp)
        target_link_libraries(vellum-grouping-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.grouping COMMAND vellum-grouping-test)

        add_executable(vellum-blend-mode-test
            graphics/tests/blend_mode_test.cpp)
        target_link_libraries(vellum-blend-mode-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.blend-mode COMMAND vellum-blend-mode-test)

        add_executable(vellum-layer-cache-test
            graphics/tests/layer_cache_test.cpp)
        target_link_libraries(vellum-layer-cache-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.layer-cache COMMAND vellum-layer-cache-test)

        add_executable(vellum-vector-asset-test
            graphics/tests/vector_asset_test.cpp)
        target_link_libraries(vellum-vector-asset-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.vector-asset COMMAND vellum-vector-asset-test)
        add_executable(vellum-plot-test
            graphics/tests/plot_test.cpp)
        target_link_libraries(vellum-plot-test PRIVATE Vellum::Graphics Threads::Threads)
        add_test(NAME vellum.plot COMMAND vellum-plot-test)

        add_executable(vellum-text-layout-test
            graphics/tests/text_layout_test.cpp)
        target_link_libraries(vellum-text-layout-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.text-layout COMMAND vellum-text-layout-test)

        add_executable(vellum-damage-test
            graphics/tests/damage_test.cpp)
        target_link_libraries(vellum-damage-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.damage COMMAND vellum-damage-test)

        add_executable(vellum-token-receipts-test
            graphics/tests/token_receipts_test.cpp)
        target_link_libraries(vellum-token-receipts-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.token-receipts COMMAND vellum-token-receipts-test)
        add_executable(vellum-animation-test
            graphics/tests/animation_test.cpp)
        target_include_directories(vellum-animation-test PRIVATE graphics/src)
        target_link_libraries(vellum-animation-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.animation COMMAND vellum-animation-test)
        add_executable(vellum-feature-versions-test
            graphics/tests/feature_versions_test.cpp)
        target_link_libraries(vellum-feature-versions-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.feature-versions COMMAND vellum-feature-versions-test)

        add_executable(vellum-frame-pump-test
            foundation/tests/frame_pump_test.cpp)
        target_link_libraries(vellum-frame-pump-test PRIVATE Vellum::Foundation)
        add_test(NAME vellum.frame-pump COMMAND vellum-frame-pump-test)

        add_executable(vellum-frame-driver-test
            graphics/tests/frame_driver_test.cpp)
        target_link_libraries(vellum-frame-driver-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.frame-driver COMMAND vellum-frame-driver-test)

        add_executable(vellum-effect-test
            graphics/tests/effect_test.cpp)
        target_link_libraries(vellum-effect-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.effects COMMAND vellum-effect-test)

        add_executable(vellum-render-cache-test
            graphics/tests/render_cache_test.cpp)
        target_include_directories(vellum-render-cache-test PRIVATE graphics/src)
        target_link_libraries(vellum-render-cache-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.render-cache COMMAND vellum-render-cache-test)

        add_executable(vellum-web-canvas-shell-lowering-test
            web/tests/canvas_shell_lowering_test.cpp)
        target_include_directories(vellum-web-canvas-shell-lowering-test
            PRIVATE web/src)
        target_link_libraries(vellum-web-canvas-shell-lowering-test PRIVATE Vellum::Graphics)
        add_test(NAME vellum.web.canvas-shell-lowering
            COMMAND vellum-web-canvas-shell-lowering-test)
    endif()

    if(TARGET vellum-authoring)
        add_executable(vellum-authoring-test
            authoring/tests/js_application_test.cpp)
        target_link_libraries(vellum-authoring-test PRIVATE Vellum::Authoring)
        add_test(NAME vellum.authoring COMMAND vellum-authoring-test)
        add_executable(vellum-authoring-phase3-fixture-test
            authoring/tests/phase3_fixture_test.cpp)
        target_link_libraries(
            vellum-authoring-phase3-fixture-test PRIVATE Vellum::Authoring)
        if(VELLUM_AUTHORING_TEST_BUNDLE)
            if(NOT EXISTS "${VELLUM_AUTHORING_TEST_BUNDLE}")
                message(FATAL_ERROR
                    "VELLUM_AUTHORING_TEST_BUNDLE does not exist: "
                    "${VELLUM_AUTHORING_TEST_BUNDLE}")
            endif()
            add_test(NAME vellum.authoring-ui-bundle
                COMMAND vellum-authoring-test "${VELLUM_AUTHORING_TEST_BUNDLE}")
        endif()
        if(VELLUM_PHASE3_TEST_BUNDLE)
            if(NOT EXISTS "${VELLUM_PHASE3_TEST_BUNDLE}")
                message(FATAL_ERROR
                    "VELLUM_PHASE3_TEST_BUNDLE does not exist: "
                    "${VELLUM_PHASE3_TEST_BUNDLE}")
            endif()
            add_test(NAME vellum.authoring-phase3-fixture
                COMMAND vellum-authoring-phase3-fixture-test
                    "${VELLUM_PHASE3_TEST_BUNDLE}")
        endif()
    endif()

    if(TARGET vellum-gpu)
        add_executable(vellum-dawn-provider-topology-test
            graphics/tests/dawn_provider_topology_test.cpp)
        target_link_libraries(vellum-dawn-provider-topology-test PRIVATE
            Vellum::Gpu Vellum::DawnHeaders)
        set_target_properties(vellum-dawn-provider-topology-test PROPERTIES
            MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
            BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
        add_test(NAME vellum.dawn-provider-bootstrap
            COMMAND vellum-dawn-provider-topology-test)
        if(APPLE)
            set(_vellum_provider_map_args)
            foreach(_map IN LISTS VELLUM_PROVIDER_LINK_MAPS)
                list(APPEND _vellum_provider_map_args "--provider-map=${_map}")
            endforeach()
        endif()
        add_test(NAME vellum.dawn-provider-topology
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/graphics/tests/test_dawn_provider_topology.py"
                "$<TARGET_FILE:vellum-dawn-provider-topology-test>"
                "$<TARGET_FILE:vellum-gpu>"
                "$<TARGET_FILE:vellum-skia-dawn-provider>"
                ${_vellum_provider_map_args})
        if(CMAKE_SYSTEM_NAME STREQUAL "Windows")
            add_test(NAME vellum.provider-std-exceptions
                COMMAND "${CMAKE_COMMAND}" "-DMAP=${VELLUM_WINDOWS_PROVIDER_MAP}"
                    -P "${CMAKE_CURRENT_SOURCE_DIR}/gpu-runtime/tests/check_windows_std_exceptions.cmake")
        endif()
        if(APPLE)
            # Every in-tree consumer of the provider (apps, tools and tests)
            # finds each symbol it binds or coalesces exported by the built
            # provider. A coalesced one that is missing would link and load,
            # and leave the consumer with its own copy of a Vellum singleton.
            # The provider's definitions come from its link map, so one the
            # export list let the linker strip still counts.
            add_test(NAME vellum.provider-exports-in-tree
                COMMAND "${Python3_EXECUTABLE}" -I
                    "${CMAKE_CURRENT_SOURCE_DIR}/scripts/provider_exports.py" check
                    --build-dir "${CMAKE_CURRENT_BINARY_DIR}"
                    --provider "$<TARGET_FILE:vellum-skia-dawn-provider>"
                    ${_vellum_provider_map_args}
                WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
            # A provider built for release carries no development hook. The SDK
            # builder repeats this over the finished install tree.
            if(VELLUM_ENABLE_MIRROR AND NOT VELLUM_ENABLE_DEV_HOOKS AND NOT VELLUM_ENABLE_TRACING)
                add_test(NAME vellum.release-hooks-in-tree
                    COMMAND "${Python3_EXECUTABLE}" -I
                        "${CMAKE_CURRENT_SOURCE_DIR}/scripts/check_release_hooks.py"
                        "$<TARGET_FILE:vellum-skia-dawn-provider>"
                    WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
            endif()
            # Every out-of-line function, constructor, destructor and data the
            # installed public headers declare, and the provider defines, is
            # exported, whether or not a known consumer calls it yet. Installs
            # this build to a scratch prefix to read its headers.
            add_test(NAME vellum.provider-public-api
                COMMAND "${Python3_EXECUTABLE}" -I
                    "${CMAKE_CURRENT_SOURCE_DIR}/scripts/provider_exports.py" public
                    --install-build "${CMAKE_CURRENT_BINARY_DIR}"
                    --provider "$<TARGET_FILE:vellum-skia-dawn-provider>"
                    ${_vellum_provider_map_args}
                    # Service discovery's own library exports its part of the API.
                    "$<$<TARGET_EXISTS:vellum-mirror-service-discovery>:--also-exported-by=$<TARGET_FILE:vellum-mirror-service-discovery>>"
                WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
            # TIMEOUT is a hang guard, not a speed target. Run alone on the
            # gpu-macos lane, this test takes 300-460 s on the m5studio and
            # studio runners and 520-830 s on the slower m5 and m1 runners. All
            # three timeouts at 900 s were on m5 runners, two of them beside
            # vellum.install-consumer-nested-libdir, which then took 860-930 s
            # instead of 270-340 s. 1800 s is about twice the slowest pass
            # alone. The lock keeps the two installers apart in one ctest run.
            set_tests_properties(vellum.provider-public-api PROPERTIES
                TIMEOUT 1800
                RESOURCE_LOCK vellum-install-heavy)
            # The provider is dead-stripped against its export list: unreachable
            # archive code is gone, and exports, initializers and Objective-C
            # classes remain.
            add_test(NAME vellum.provider-dead-strip
                COMMAND "${Python3_EXECUTABLE}"
                    "${CMAKE_CURRENT_SOURCE_DIR}/graphics/tests/test_provider_dead_strip.py"
                    "$<TARGET_FILE:vellum-skia-dawn-provider>"
                    ${_vellum_provider_map_args})
            string(TOUPPER "${CMAKE_BUILD_TYPE}" _vellum_build_type_upper)
            if(CMAKE_CONFIGURATION_TYPES)
                add_test(NAME vellum.provider-release-symbols CONFIGURATIONS Release
                    COMMAND "${Python3_EXECUTABLE}"
                        "${CMAKE_CURRENT_SOURCE_DIR}/graphics/tests/test_provider_release_symbols.py"
                        "$<TARGET_FILE:vellum-skia-dawn-provider>")
            elseif(_vellum_build_type_upper STREQUAL "RELEASE")
                add_test(NAME vellum.provider-release-symbols
                    COMMAND "${Python3_EXECUTABLE}"
                        "${CMAKE_CURRENT_SOURCE_DIR}/graphics/tests/test_provider_release_symbols.py"
                        "$<TARGET_FILE:vellum-skia-dawn-provider>")
            endif()
        endif()

        add_executable(vellum-legacy-config-caller-test
            graphics/tests/legacy_config_caller_test.cpp)
        target_include_directories(vellum-legacy-config-caller-test BEFORE PRIVATE
            "${CMAKE_CURRENT_SOURCE_DIR}/graphics/tests/legacy_include")
        target_link_libraries(vellum-legacy-config-caller-test PRIVATE Vellum::Gpu)
        set_target_properties(vellum-legacy-config-caller-test PROPERTIES
            MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
            BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
        add_test(NAME vellum.legacy-config-caller
            COMMAND vellum-legacy-config-caller-test)

        add_executable(vellum-gpu-style-test
            graphics/tests/gpu_style_test.cpp)
        target_link_libraries(vellum-gpu-style-test PRIVATE Vellum::Gpu Vellum::DawnHeaders)

        add_executable(vellum-gpu-frame-readback-test
            graphics/tests/gpu_frame_readback_test.cpp)
        target_link_libraries(vellum-gpu-frame-readback-test PRIVATE Vellum::Gpu Vellum::DawnHeaders)
        target_include_directories(vellum-gpu-frame-readback-test PRIVATE
            ${CMAKE_CURRENT_SOURCE_DIR}/graphics/src)
        add_test(NAME vellum.gpu.frame_readback_has_pixels
            COMMAND vellum-gpu-frame-readback-test)

        add_executable(vellum-text-shaping-concurrency-test
            graphics/tests/text_shaping_concurrency_test.cpp)
        target_link_libraries(
            vellum-text-shaping-concurrency-test PRIVATE Vellum::Gpu)
        if(TARGET vellum-authoring)
            find_program(VELLUM_TEXT_ANCHOR_NODE NAMES node)
            add_executable(vellum-text-anchor-render authoring/tests/text_anchor_render.cpp)
            target_include_directories(vellum-text-anchor-render PRIVATE authoring/src)
            target_link_libraries(vellum-text-anchor-render
                PRIVATE Vellum::Authoring Vellum::Gpu Vellum::DawnHeaders)
            if(VELLUM_TEXT_ANCHOR_NODE)
                add_test(NAME vellum.gpu.imported-text-anchor
                    COMMAND "${Python3_EXECUTABLE}"
                            "${CMAKE_CURRENT_SOURCE_DIR}/authoring/tests/run_text_anchor_browser.py"
                            $<TARGET_FILE:vellum-text-anchor-render> "${VELLUM_TEXT_ANCHOR_NODE}")
                set_tests_properties(vellum.gpu.imported-text-anchor PROPERTIES
                    SKIP_RETURN_CODE 77 LABELS gui)
            endif()
        endif()
        add_test(NAME vellum.gpu.text-shaping-concurrency
            COMMAND vellum-text-shaping-concurrency-test)

        foreach(_vellum_fixture IN ITEMS
                packaged_text_fallback_weights
                repeating_linear_gradient_non_square
                outset_shadow_spread_diagonal
                attributed_text_runs_materialization
                textured_triangle_mesh
                scene_version_refusal
                node_transform_rotation_scale
                group_opacity_layers
                per_corner_radii
                radii_overflow_scaling
                faded_command_layers
                nested_faded_shadow_layers
                transformed_shadow_and_text
                path_fill_rule_and_stroke
                path_arc_gradient_and_refusal
                path_damage_bounds_contain_paint)
            add_test(NAME "vellum.gpu.${_vellum_fixture}"
                COMMAND vellum-gpu-style-test "${_vellum_fixture}")
        endforeach()

        add_executable(vellum-gpu-grouping-test
            graphics/tests/gpu_grouping_test.cpp)
        target_link_libraries(vellum-gpu-grouping-test PRIVATE Vellum::Gpu Vellum::DawnHeaders)
        foreach(_vellum_fixture IN ITEMS
                nested_rounded_and_path_clips
                transformed_clip
                subtree_clip_keeps_own_shadow
                clipped_text_overflow
                alpha_and_luminance_masks
                isolated_overlap_matches_flat
                grouping_version_refusal)
            add_test(NAME "vellum.gpu.${_vellum_fixture}"
                COMMAND vellum-gpu-grouping-test "${_vellum_fixture}")
        endforeach()

        add_executable(vellum-gpu-blend-test
            graphics/tests/gpu_blend_test.cpp)
        target_link_libraries(vellum-gpu-blend-test PRIVATE Vellum::Gpu Vellum::DawnHeaders)
        foreach(_vellum_fixture IN ITEMS
                tier1_mode_captures
                tier2_mode_captures
                blend_with_opacity
                blend_stays_inside_an_isolated_parent
                blend_layer_cache_matches_direct
                blend_version_refusal
                clearing_blend_scope_is_the_enclosing_group
                source_out_clears_beyond_its_source
                masked_blend_refusal)
            add_test(NAME "vellum.gpu.${_vellum_fixture}"
                COMMAND vellum-gpu-blend-test "${_vellum_fixture}")
        endforeach()

        # DesignIR to GPU pixels: Node normalizes and materializes a DesignIR
        # document into a retained tree, which the native materializer lowers
        # and Skia Graphite draws.
        if(TARGET vellum-authoring)
            find_program(VELLUM_NODE_EXECUTABLE node)
            add_executable(vellum-design-gpu-test authoring/tests/design_gpu_test.cpp)
            target_include_directories(vellum-design-gpu-test PRIVATE authoring/src)
            target_link_libraries(vellum-design-gpu-test PRIVATE
                Vellum::Authoring Vellum::Gpu Vellum::DawnHeaders)
            if(VELLUM_NODE_EXECUTABLE)
                add_test(NAME vellum.gpu.design-ir-compositing
                    COMMAND "${Python3_EXECUTABLE}"
                        "${CMAKE_CURRENT_SOURCE_DIR}/authoring/tests/run_design_gpu.py"
                        "${VELLUM_NODE_EXECUTABLE}"
                        "${CMAKE_CURRENT_SOURCE_DIR}/authoring/tests/design_gpu_tree.mjs"
                        "$<TARGET_FILE:vellum-design-gpu-test>")
            else()
                message(STATUS "Vellum: Node.js not found; skipping the DesignIR GPU test")
            endif()
        endif()
    endif()

    # This consumer proves that the native CMake package is relocatable. A
    # WebAssembly configure produces a target-architecture package, so driving
    # its consumer with the host compiler would only report a false
    # 32-bit/64-bit package-version mismatch.
    if(NOT EMSCRIPTEN)
        add_test(NAME vellum.install-consumer
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_INSTALL_CONSUMER_SOURCE=${CMAKE_CURRENT_SOURCE_DIR}/apps/minimal-scene"
                "-DVELLUM_INSTALL_CONSUMER_MEASURES_TEXT=$<TARGET_EXISTS:vellum-gpu>"
                "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                "-DTEST_CONFIG=$<CONFIG>"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunInstallConsumer.cmake")
        # The installed Vellum::Value target, used on its own the way an
        # integration package uses it.
        add_test(NAME vellum.value.install-consumer
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_INSTALL_CONSUMER_SOURCE=${CMAKE_CURRENT_SOURCE_DIR}/foundation/tests/value/install_consumer"
                "-DVELLUM_INSTALL_CONSUMER_WORK=value-install-consumer-test"
                "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                "-DTEST_CONFIG=$<CONFIG>"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunInstallConsumer.cmake")
        add_test(NAME vellum.install-arch-guard
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                "-DTEST_CONFIG=$<CONFIG>"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunArchGuardConsumer.cmake")
        if(TARGET vellum-gpu)
            add_test(NAME vellum.install-consumer-nested-libdir
                COMMAND "${CMAKE_COMMAND}"
                    "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                    "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                    "-DVELLUM_SKIA_DIR=${VELLUM_SKIA_DIR}"
                    "-DVELLUM_ENABLE_MIRROR=${VELLUM_ENABLE_MIRROR}"
                    "-DVELLUM_MIRROR_DEPS_DIR=${VELLUM_MIRROR_DEPS_DIR}"
                "-DTEST_CONFIG=$<CONFIG>"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunNestedInstallConsumer.cmake")
            # Installs and compiles for minutes, like vellum.provider-public-api,
            # which holds the same lock so the two never share the "other"
            # ctest process. Both lasted 3x longer than usual when they did.
            set_tests_properties(vellum.install-consumer-nested-libdir PROPERTIES
                RESOURCE_LOCK vellum-install-heavy)
            add_test(NAME vellum.install-legacy-config-consumer
                COMMAND "${CMAKE_COMMAND}"
                    "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                    "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                    "-DVELLUM_INSTALL_CONSUMER_SOURCE=${CMAKE_CURRENT_SOURCE_DIR}/graphics/tests/legacy_install_consumer"
                    "-DVELLUM_INSTALL_CONSUMER_WORK=legacy-install-consumer-test"
                    "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                    "-DTEST_CONFIG=$<CONFIG>"
                    -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunInstallConsumer.cmake")
        endif()
    endif()
    add_test(NAME vellum.sdk-artifact
        COMMAND "${Python3_EXECUTABLE}"
            -m unittest cli.tests.test_sdk_artifact
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.authoring-phase3-contracts
        COMMAND "${Python3_EXECUTABLE}"
            authoring/tests/test_phase3_contracts.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.authoring-illustrator-to-svg
        COMMAND "${Python3_EXECUTABLE}"
            authoring/adapters/illustrator/test_illustrator_to_svg.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    # The design-tool JS moved from Pulp must stay Pulp's bytes at the commit
    # each apps/design-tool/moves/ manifest names, apart from its listed
    # respelling.
    add_test(NAME vellum.design-tool-verbatim-move
        COMMAND "${Python3_EXECUTABLE}"
            apps/design-tool/test_verify_verbatim_move.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.cli-illustrator-to-svg
        COMMAND "${Python3_EXECUTABLE}"
            cli/tests/test_illustrator_cli.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.source-contracts
        COMMAND "${Python3_EXECUTABLE}" scripts/check_source_contracts.py --strict
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    if(TARGET vellum-source-adapter)
        add_test(NAME vellum.source-adapter-detect
            COMMAND "${Python3_EXECUTABLE}"
                authoring/design_pipeline/tests/test_source_adapter_detect.py
                "$<TARGET_FILE:vellum-source-adapter>"
            WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    endif()
    add_test(NAME vellum.fidelity-golden-regression
        COMMAND "${Python3_EXECUTABLE}" tools/fidelity/test_golden_regression.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.fidelity-layout-parity
        COMMAND "${Python3_EXECUTABLE}" tools/fidelity/test_layout_parity.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.fidelity-region-diff
        COMMAND "${Python3_EXECUTABLE}" tools/fidelity/test_region_diff.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    if(TARGET vellum-design-ab)
        add_test(NAME vellum.design-ab
            COMMAND "${Python3_EXECUTABLE}"
                authoring/design_pipeline/tests/test_design_ab.py
                "$<TARGET_FILE:vellum-design-ab>"
            WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    endif()
    add_test(NAME vellum.fidelity-montage
        COMMAND "${Python3_EXECUTABLE}" tools/fidelity/test_montage.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.fidelity-reference-diff
        COMMAND "${Python3_EXECUTABLE}" tools/fidelity/test_reference_diff.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.source-support-manifest
        COMMAND "${Python3_EXECUTABLE}"
            scripts/test_source_support_manifest.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.parity-packaging-unit
        COMMAND "${Python3_EXECUTABLE}"
            tools/parity/packaging/test_packaging_lane.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.parity-harness-unit
        COMMAND "${Python3_EXECUTABLE}"
            tools/parity/test_parity_harness.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.parity-frames-lane-unit
        COMMAND "${Python3_EXECUTABLE}"
            tools/parity/test_frames_lane.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.ci-runner-policy
        COMMAND "${Python3_EXECUTABLE}"
            scripts/test_ci_runner_policy.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    # Unit tests of scripts/provider_exports.py: fixtures, and on macOS a
    # provider and consumer the test links itself. The build-tree check is
    # vellum.provider-exports-in-tree.
    add_test(NAME vellum.provider-exports
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_provider_exports.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.release-hooks
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_check_release_hooks.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.renderer-lock-drift
        COMMAND "${Python3_EXECUTABLE}" -I scripts/check_renderer_lock.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.renderer-lock-drift-unit
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_check_renderer_lock.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.renderer-platform-evidence-unit
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_renderer_platform_evidence.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.skia-dawn-platform-selection
        COMMAND "${CMAKE_COMMAND}" "-DWORK_DIR=${CMAKE_CURRENT_BINARY_DIR}" -P
            "${CMAKE_CURRENT_SOURCE_DIR}/scripts/test_skia_dawn_platform_selection.cmake"
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.threejs-payload
        COMMAND "${Python3_EXECUTABLE}" -I scripts/check_threejs_payload.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.threejs-payload-unit
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_check_threejs_payload.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.gpu-runtime-artifact-unit
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_verify_gpu_runtime_artifact.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.sdk-artifact-builder-unit
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_build_sdk_artifact.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.rmlui-sdk-artifact-unit
        COMMAND "${Python3_EXECUTABLE}" -I scripts/test_verify_rmlui_sdk_artifact.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    # Native Perfetto tracing stays out of a default build and is wired once
    # in a tracing build: the source and pin checks, then the built tree
    # against the option it was configured with.
    if(VELLUM_ENABLE_TRACING)
        set(_vellum_tracing_expect on)
    else()
        set(_vellum_tracing_expect off)
    endif()
    add_test(NAME vellum.tracing-source
        COMMAND "${Python3_EXECUTABLE}" -I tools/tracing/check_tracing.py
            source "${CMAKE_CURRENT_SOURCE_DIR}"
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.draco-source
        COMMAND "${Python3_EXECUTABLE}" -I tools/draco/check_draco.py
            source "${CMAKE_CURRENT_SOURCE_DIR}"
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    if(VELLUM_ENABLE_DRACO)
        set(_vellum_draco_expect on)
    else()
        set(_vellum_draco_expect off)
    endif()
    if(VELLUM_ENABLE_MIRROR)
        add_test(NAME vellum.draco-build-state
            COMMAND "${Python3_EXECUTABLE}" -I tools/draco/check_draco.py
                build "${CMAKE_CURRENT_SOURCE_DIR}" "${CMAKE_CURRENT_BINARY_DIR}"
                --expect ${_vellum_draco_expect}
                ${_vellum_provider_map_args}
            WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    endif()
    add_test(NAME vellum.draco-check-unit
        COMMAND "${Python3_EXECUTABLE}" -I tools/draco/test_check_draco.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.tracing-check-unit
        COMMAND "${Python3_EXECUTABLE}" -I tools/tracing/test_check_tracing.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.tracing-slice-names
        COMMAND "${Python3_EXECUTABLE}" -I tools/tracing/check_slice_names.py
            "${CMAKE_CURRENT_SOURCE_DIR}"
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.tracing-slice-names-unit
        COMMAND "${Python3_EXECUTABLE}" -I tools/tracing/test_check_slice_names.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    # The guard reads CMake's own system variables. Each probe sets them as a
    # cross-compile would; the VELLUM_TRACING_SYSTEM and VELLUM_TRACING_ARCH
    # cache entries the guard once read are passed too, to prove they no longer
    # bypass it.
    set(_vellum_tracing_probes
        "Linux|x86_64|"
        "Windows|AMD64|"
        "Darwin|x86_64|"
        "Linux|x86_64|bypass"
        "Darwin|x86_64|bypass"
        "Darwin|arm64|x86_64"
        "Darwin|arm64|arm64$<SEMICOLON>x86_64")
    foreach(_vellum_probe IN LISTS _vellum_tracing_probes)
        string(REPLACE "|" ";" _vellum_probe_parts "${_vellum_probe}")
        list(GET _vellum_probe_parts 0 _vellum_probe_system)
        list(GET _vellum_probe_parts 1 _vellum_probe_arch)
        list(LENGTH _vellum_probe_parts _vellum_probe_length)
        set(_vellum_probe_extra)
        set(_vellum_probe_tag "")
        if(_vellum_probe_length GREATER 2)
            list(GET _vellum_probe_parts 2 _vellum_probe_tag)
        endif()
        if(_vellum_probe_tag STREQUAL "bypass")
            set(_vellum_probe_extra -DVELLUM_TRACING_SYSTEM=Darwin -DVELLUM_TRACING_ARCH=arm64)
        elseif(_vellum_probe_tag)
            set(_vellum_probe_extra "-DCMAKE_OSX_ARCHITECTURES=${_vellum_probe_tag}")
        endif()
        string(REGEX REPLACE "[^A-Za-z0-9]" "-"
            _vellum_probe_name "${_vellum_probe_system}-${_vellum_probe_arch}-${_vellum_probe_tag}")
        add_test(NAME vellum.tracing-refused-${_vellum_probe_name}
            COMMAND "${CMAKE_COMMAND}" -S tools/tracing/platform-probe
                -B "${CMAKE_CURRENT_BINARY_DIR}/tracing-probe-${_vellum_probe_name}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                -DVELLUM_ENABLE_TRACING=ON -DVELLUM_ENABLE_MIRROR=ON
                -DCMAKE_SYSTEM_NAME=${_vellum_probe_system}
                -DCMAKE_SYSTEM_PROCESSOR=${_vellum_probe_arch}
                ${_vellum_probe_extra}
            WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
        set_tests_properties(vellum.tracing-refused-${_vellum_probe_name} PROPERTIES
            PASS_REGULAR_EXPRESSION "supported only on macos-arm64")
    endforeach()
    add_test(NAME vellum.tracing-build-state
        COMMAND "${Python3_EXECUTABLE}" -I tools/tracing/check_tracing.py
            build "${CMAKE_CURRENT_SOURCE_DIR}" "${CMAKE_CURRENT_BINARY_DIR}"
            --expect ${_vellum_tracing_expect}
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.provenance-unit
        COMMAND "${Python3_EXECUTABLE}"
            tools/provenance/test_verify_extraction.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.mirror-export-unit
        COMMAND "${Python3_EXECUTABLE}"
            tools/provenance/test_verify_mirror_export.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    # The Pulp identity of mirror/ needs a Pulp checkout, which only the
    # required provenance lanes have; they run this verifier with --pulp-root.
    # Every other retirement check, including the mirror edge scan, runs here.
    add_test(NAME vellum.provenance-retirement
        COMMAND "${Python3_EXECUTABLE}"
            tools/provenance/verify_extraction.py --defer-mirror-identity
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.downstream-consumer-registry-unit
        COMMAND "${Python3_EXECUTABLE}"
            tools/provenance/test_verify_downstream_consumers.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.downstream-consumer-registry
        COMMAND "${Python3_EXECUTABLE}"
            tools/provenance/verify_downstream_consumers.py
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.mirror-package-unit
        COMMAND "${Python3_EXECUTABLE}" -m unittest discover
            -s tools/mirror -p "test_*.py"
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    add_test(NAME vellum.mirror-platform-record-gate
        COMMAND "${Python3_EXECUTABLE}" -m unittest
            tools.mirror.test_platform_cmake.PlatformCmakeTests
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    # Evaluates VellumMirror.cmake for each declared platform with a stand-in
    # planner, so it runs whether or not this build enabled the mirror.
    add_test(NAME vellum.mirror-platform-targets
        COMMAND "${Python3_EXECUTABLE}" -m unittest
            tools.mirror.test_mirror_platform_targets
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
    if(VELLUM_PACKAGE_HAS_MIRROR)
        add_test(NAME vellum.mirror-export-targets
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                "-DVELLUM_LINUX_CXX_RUNTIME=${VELLUM_PACKAGE_LINUX_CXX_RUNTIME}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunMirrorExportConsumer.cmake")
        set(_vellum_view_audio_archive_arg)
        if(DEFINED VELLUM_VIEW_AUDIO_ARCHIVE AND
           NOT VELLUM_VIEW_AUDIO_ARCHIVE STREQUAL "")
            set(_vellum_view_audio_archive_arg
                "-DVELLUM_VIEW_AUDIO_ARCHIVE=${VELLUM_VIEW_AUDIO_ARCHIVE}")
        endif()
        set(_vellum_gpu_runtime_prefix_arg)
        if(DEFINED VELLUM_GPU_RUNTIME_PREFIX AND
           NOT VELLUM_GPU_RUNTIME_PREFIX STREQUAL "")
            set(_vellum_gpu_runtime_prefix_arg
                "-DVELLUM_GPU_RUNTIME_PREFIX=${VELLUM_GPU_RUNTIME_PREFIX}")
        endif()
        # Linux and Windows have their own proof; this one reads Mach-O images.
        set(_vellum_mirror_consumer_script RunMirrorConsumer.cmake)
        if(CMAKE_SYSTEM_NAME MATCHES "^(Linux|Windows)$")
            set(_vellum_mirror_consumer_script RunPortableMirrorConsumer.cmake)
        endif()
        add_test(NAME vellum.mirror-install-consumer
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_MIRROR_ORIGIN=${VELLUM_MIRROR_ORIGIN_SHA}"
                "-DVELLUM_MIRROR_DEPS_DIR=${VELLUM_MIRROR_DEPS_DIR}"
                "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                "-DPython3_EXECUTABLE=${Python3_EXECUTABLE}"
                "-DVELLUM_TARGET_SYSTEM_NAME=${CMAKE_SYSTEM_NAME}"
                "-DVELLUM_GENERATOR=${CMAKE_GENERATOR}"
                "-DVELLUM_GENERATOR_PLATFORM=${CMAKE_GENERATOR_PLATFORM}"
                "-DVELLUM_GENERATOR_INSTANCE=${CMAKE_GENERATOR_INSTANCE}"
                "-DVELLUM_CXX_COMPILER=${CMAKE_CXX_COMPILER}"
                "-DVELLUM_PROVIDER_LINK_MAPS=${VELLUM_PROVIDER_LINK_MAPS}"
                "-DVELLUM_ENABLE_V8=${VELLUM_MIRROR_HAS_V8}"
                "-DVELLUM_V8_VERSION=${VELLUM_V8_VERSION}"
                "-DVELLUM_INSTALL_THREEJS=${VELLUM_INSTALL_THREEJS}"
                "-DVELLUM_PULP_CENSUS_LIBRARIES=${VELLUM_PULP_CENSUS_LIBRARIES}"
                ${_vellum_gpu_runtime_prefix_arg}
                ${_vellum_view_audio_archive_arg}
                "-DVELLUM_INSTALL_BINDIR=${CMAKE_INSTALL_BINDIR}"
                "-DTEST_CONFIG=$<CONFIG>"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tools/mirror/${_vellum_mirror_consumer_script}")
        set_property(TEST vellum.mirror-install-consumer APPEND PROPERTY LABELS gui)
        # An installed consumer reaches Vellum's value model through the view
        # unit alone.
        add_test(NAME vellum.mirror-value-consumer
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_INSTALL_CONSUMER_SOURCE=${CMAKE_CURRENT_SOURCE_DIR}/tools/mirror/value-consumer"
                "-DVELLUM_INSTALL_CONSUMER_WORK=mirror-value-consumer-test"
                "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                "-DTEST_CONFIG=$<CONFIG>"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunInstallConsumer.cmake")
        # Build-time script bytecode through the installed helper, generator
        # and encoder, registered with the installed view-script unit.
        add_test(NAME vellum.mirror-js-bytecode-consumer
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_INSTALL_CONSUMER_SOURCE=${CMAKE_CURRENT_SOURCE_DIR}/tools/mirror/js-bytecode-consumer"
                "-DVELLUM_INSTALL_CONSUMER_WORK=mirror-js-bytecode-consumer-test"
                "-DVELLUM_INSTALL_LIBDIR=${CMAKE_INSTALL_LIBDIR}"
                "-DTEST_CONFIG=$<CONFIG>"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunInstallConsumer.cmake")
        add_test(NAME vellum.mirror-js-bytecode-collision
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunJsBytecodeCollision.cmake")
        add_test(NAME vellum.mirror-js-bytecode-cross-configure
            COMMAND "${CMAKE_COMMAND}"
                "-DVELLUM_SOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}"
                "-DVELLUM_BUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}"
                "-DVELLUM_CXX_COMPILER=${CMAKE_CXX_COMPILER}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/RunJsBytecodeCrossConfigure.cmake")
        # vellum_add_js_bytecode() end to end for the framework test that checks
        # its blobs: the generator is built from the build tree's unit include
        # roots, like the framework tests, and runs from the build tree.
        set(VELLUM_JS_BYTECODE_GENERATOR_SOURCE
            "${CMAKE_CURRENT_SOURCE_DIR}/cmake/vellum_js_bytecode_main.cpp")
        set(VELLUM_JS_BYTECODE_ENCODER
            "${CMAKE_CURRENT_SOURCE_DIR}/framework/tools/cmake/scripts/encode_binary_data.py")
        set(VELLUM_JS_BYTECODE_EXTRA_INCLUDES
            ${_vellum_mirror_public_includes}
            "${VELLUM_MIRROR_BUILD_INFO_DIR}"
            "${VELLUM_MIRROR_CHOC_ROOT}")
        if(TARGET vellum-tracing)
            set(VELLUM_JS_BYTECODE_EXTRA_LINK_LIBRARIES vellum-tracing)
        endif()
        include(cmake/VellumJsBytecode.cmake)
        set(_vellum_js_bytecode_fixture
            "${CMAKE_CURRENT_SOURCE_DIR}/fixtures/js-bytecode/bytecode_fixture.js")
        configure_file("${_vellum_js_bytecode_fixture}"
            "${CMAKE_CURRENT_BINARY_DIR}/js-bytecode/bytecode_bridge_fixture.js" COPYONLY)
        vellum_add_js_bytecode(js_bytecode_embed_fixture
            SOURCES "${_vellum_js_bytecode_fixture}")
        vellum_add_js_bytecode(js_bytecode_embed_bridge_fixture
            SOURCES "${CMAKE_CURRENT_BINARY_DIR}/js-bytecode/bytecode_bridge_fixture.js"
            NAMESPACE js_bytecode_embed_fixture
            WIDGET_BRIDGE_SCRIPT)
        get_property(_vellum_js_bytecode_generator GLOBAL PROPERTY VELLUM_JS_BYTECODE_GENERATOR_TARGET)
        if(_vellum_js_bytecode_generator AND TARGET "${_vellum_js_bytecode_generator}")
            set_target_properties("${_vellum_js_bytecode_generator}" PROPERTIES
                CXX_STANDARD 20
                MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})
            if(TARGET vellum-skia-dawn-provider)
                set_target_properties("${_vellum_js_bytecode_generator}" PROPERTIES
                    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
            endif()
        endif()
        # Behavior tests of the framework units (ctest label `framework`).
        add_subdirectory(tools/framework-tests)
        if(TARGET yogacore)
            # The mirror recipe builds yogacore with RTTI (as Pulp does); prove
            # it took effect in the built archive, not only in the plan.
            add_test(NAME vellum.mirror-yoga-shared-exception-typeinfo
                COMMAND "${Python3_EXECUTABLE}"
                    tools/mirror/check_shared_exception_typeinfo.py "$<TARGET_FILE:yogacore>"
                    "$<TARGET_FILE:vellum-skia-dawn-provider>"
                WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}")
        endif()
    endif()
endif()

set(_vellum_install_targets vellum-foundation vellum-value vellum-runtime vellum-component-abi)
if(VELLUM_ENABLE_GRAPHICS)
    list(APPEND _vellum_install_targets vellum-graphics)
    if(TARGET vellum-gpu)
        list(APPEND _vellum_install_targets vellum-gpu)
    endif()
endif()
if(TARGET vellum-skia-dawn-provider)
    list(APPEND _vellum_install_targets vellum-skia-dawn-provider vellum-dawn-headers)
endif()
if(TARGET vellum-authoring)
    list(APPEND _vellum_install_targets vellum-authoring)
endif()

if(TARGET vellum-application-host)
    list(APPEND _vellum_install_targets vellum-application-host)
endif()

install(TARGETS ${_vellum_install_targets}
    EXPORT VellumTargets
    ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}"
    LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}"
    RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}"
    INCLUDES DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")

install(DIRECTORY foundation/include/ DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}"
    PATTERN "*.in" EXCLUDE)
install(FILES "${VELLUM_GENERATED_VERSION_HEADER}"
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vellum/foundation")
install(DIRECTORY runtime/include/ DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
if(VELLUM_ENABLE_GRAPHICS)
    install(DIRECTORY graphics/include/ DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    install(DIRECTORY assets/fonts/
        DESTINATION "${CMAKE_INSTALL_DATADIR}/vellum/fonts")
endif()
if(TARGET vellum-authoring)
    install(DIRECTORY authoring/include/ DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
endif()

# Keep the SDK's notice index and its per-dependency texts together.  Generate
# at configure time so an incomplete lock or NOTICE.md stops the install.
find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
set(_vellum_notices_dir "${CMAKE_CURRENT_BINARY_DIR}/share/vellum/notices")
execute_process(
    COMMAND "${Python3_EXECUTABLE}" -I "${CMAKE_CURRENT_SOURCE_DIR}/scripts/build_notices_manifest.py"
            --repo "${CMAKE_CURRENT_SOURCE_DIR}" --output "${_vellum_notices_dir}"
    RESULT_VARIABLE _vellum_notices_result
    OUTPUT_VARIABLE _vellum_notices_stdout
    ERROR_VARIABLE _vellum_notices_stderr)
# A changed lock, NOTICE.md or generator reconfigures, so the index never goes
# stale in an existing build tree.
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/provenance/third-party-lock.json"
    "${CMAKE_CURRENT_SOURCE_DIR}/NOTICE.md"
    "${CMAKE_CURRENT_SOURCE_DIR}/scripts/build_notices_manifest.py")
if(NOT _vellum_notices_result EQUAL 0)
    message(FATAL_ERROR "Vellum notices manifest generation failed:\n${_vellum_notices_stdout}${_vellum_notices_stderr}")
endif()
install(DIRECTORY "${_vellum_notices_dir}/"
    DESTINATION "${CMAKE_INSTALL_DATADIR}/vellum/notices")
if(BUILD_TESTING)
    add_test(NAME vellum-notices-manifest
        COMMAND "${Python3_EXECUTABLE}" -I "${CMAKE_CURRENT_SOURCE_DIR}/scripts/test_build_notices_manifest.py")
    set_tests_properties(vellum-notices-manifest PROPERTIES LABELS "pr-fast")
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND VELLUM_BUILD_TESTS)
    vellum_test_elf_unique_symbols()
    vellum_test_linux_cxx_runtime()
endif()

# Every test carries one of the pr-fast, gpu or slow class labels.
include(cmake/VellumTestClasses.cmake)
vellum_apply_test_classes("${CMAKE_CURRENT_SOURCE_DIR}/scripts/ctest_classes.json")
vellum_apply_test_offscreen()

# The system and architectures the installed binaries are built for. The
# package config reports "not found" to a consumer that targets others.
set(VELLUM_PACKAGE_SYSTEM_NAME "${CMAKE_SYSTEM_NAME}")
set(VELLUM_PACKAGE_IOS_PLATFORM "")
if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    include(cmake/VellumSkiaDawnPlatform.cmake)
    vellum_skia_dawn_ios_key("${CMAKE_SYSTEM_PROCESSOR}" VELLUM_PACKAGE_IOS_PLATFORM)
    if(NOT VELLUM_PACKAGE_IOS_PLATFORM)
        message(FATAL_ERROR "Vellum: unknown iOS SDK family for installed package")
    endif()
endif()
if(APPLE AND CMAKE_OSX_ARCHITECTURES)
    set(VELLUM_PACKAGE_ARCHITECTURES "${CMAKE_OSX_ARCHITECTURES}")
else()
    set(VELLUM_PACKAGE_ARCHITECTURES "${CMAKE_SYSTEM_PROCESSOR}")
endif()
# Whether the foundation library carries and exports the process's Perfetto
# runtime, and the Perfetto release that built it. A consumer that traces (a
# Pulp plug-in) links that runtime instead of its own and must compile against
# the same release, so the package records both.
if(VELLUM_ENABLE_TRACING AND VELLUM_PACKAGE_HAS_MIRROR)
    set(VELLUM_PACKAGE_TRACING ON)
    set(VELLUM_PACKAGE_PERFETTO_VERSION "${VELLUM_PERFETTO_VERSION}")
    set(VELLUM_PACKAGE_PERFETTO_SHA256 "${VELLUM_PERFETTO_SHA256}")
else()
    set(VELLUM_PACKAGE_TRACING OFF)
    set(VELLUM_PACKAGE_PERFETTO_VERSION "")
    set(VELLUM_PACKAGE_PERFETTO_SHA256 "")
endif()
# The installed libraries are built against this runtime; a consumer that
# picks a different one fails to link them (LNK2038), so the package config
# hands it on. Empty off MSVC.
if(MSVC)
    set(VELLUM_PACKAGE_MSVC_RUNTIME_LIBRARY "${CMAKE_MSVC_RUNTIME_LIBRARY}")
else()
    set(VELLUM_PACKAGE_MSVC_RUNTIME_LIBRARY "")
endif()
configure_package_config_file(
    cmake/VellumConfig.cmake.in
    "${CMAKE_CURRENT_BINARY_DIR}/VellumConfig.cmake"
    INSTALL_DESTINATION "${CMAKE_INSTALL_LIBDIR}/cmake/Vellum"
    PATH_VARS CMAKE_INSTALL_DATADIR CMAKE_INSTALL_BINDIR CMAKE_INSTALL_LIBDIR)
write_basic_package_version_file(
    "${CMAKE_CURRENT_BINARY_DIR}/VellumConfigVersion.cmake"
    VERSION "${PROJECT_VERSION}"
    COMPATIBILITY SameMajorVersion)

install(EXPORT VellumTargets
    FILE VellumTargets.cmake
    NAMESPACE Vellum::
    DESTINATION "${CMAKE_INSTALL_LIBDIR}/cmake/Vellum")
install(FILES
    "${CMAKE_CURRENT_BINARY_DIR}/VellumConfig.cmake"
    "${CMAKE_CURRENT_BINARY_DIR}/VellumConfigVersion.cmake"
    "${CMAKE_CURRENT_SOURCE_DIR}/cmake/VellumSkiaDawnPlatform.cmake"
    DESTINATION "${CMAKE_INSTALL_LIBDIR}/cmake/Vellum")
include(cmake/VellumWebCompat.cmake)
# Consumer helper that embeds build-time QuickJS bytecode. The generator source
# includes mirrored headers, so it installs under the mirror scope with the
# encoder; the helper finds both from the package prefix. A build tree names
# them through VELLUM_JS_BYTECODE_GENERATOR_SOURCE and VELLUM_JS_BYTECODE_ENCODER.
install(FILES cmake/VellumJsBytecode.cmake
    DESTINATION "${CMAKE_INSTALL_LIBDIR}/cmake/Vellum/js-bytecode")
install(FILES
    cmake/vellum_js_bytecode_main.cpp
    framework/tools/cmake/scripts/encode_binary_data.py
    DESTINATION "mirror/share/js-bytecode")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
    cmake/VellumJsBytecode.cmake
    cmake/vellum_js_bytecode_main.cpp)
install(FILES LICENSE.md NOTICE.md DEPENDENCIES.md
    DESTINATION "${CMAKE_INSTALL_DATADIR}/doc/Vellum")
if(VELLUM_INSTALL_THREEJS)
    if(NOT IS_DIRECTORY "${VELLUM_THREEJS_DIR}"
       OR NOT EXISTS "${VELLUM_THREEJS_DIR}/payload-manifest.json")
        message(FATAL_ERROR
            "Vellum: VELLUM_INSTALL_THREEJS needs a verified Three.js payload; "
            "VELLUM_THREEJS_DIR='${VELLUM_THREEJS_DIR}' has no payload-manifest.json")
    endif()
    install(DIRECTORY "${VELLUM_THREEJS_DIR}/"
        DESTINATION "${CMAKE_INSTALL_DATADIR}/vellum/threejs"
        COMPONENT threejs)
endif()
