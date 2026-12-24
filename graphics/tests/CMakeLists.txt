add_executable(vellum-skia-raster-surface-test skia_raster_surface_test.cpp)
target_link_libraries(vellum-skia-raster-surface-test PRIVATE Vellum::Gpu)
add_test(NAME vellum.skia-raster-surface
    COMMAND vellum-skia-raster-surface-test "${CMAKE_CURRENT_BINARY_DIR}")

add_library(vellum-scene-capture-harness STATIC
    support/scene_capture_harness.cpp
    support/gpu_test_environment.cpp)
target_include_directories(vellum-scene-capture-harness PUBLIC
    ${CMAKE_CURRENT_SOURCE_DIR})
target_link_libraries(vellum-scene-capture-harness PUBLIC
    Vellum::Gpu Vellum::DawnHeaders)
target_compile_definitions(vellum-scene-capture-harness PRIVATE
    VELLUM_CAPTURE_GOLDEN_DIR="${CMAKE_CURRENT_SOURCE_DIR}/fixtures/capture"
    VELLUM_CAPTURE_IMAGE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/fixtures/images"
    VELLUM_CAPTURE_BUILD_GOLDEN_ROOT="${CMAKE_CURRENT_BINARY_DIR}")
set_target_properties(vellum-scene-capture-harness PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})

add_executable(vellum-scene-capture-harness-test
    scene_capture_harness_test.cpp)
target_link_libraries(vellum-scene-capture-harness-test PRIVATE
    vellum-scene-capture-harness)
set_target_properties(vellum-scene-capture-harness-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")

set(_vellum_scene_capture_goldens
    "${CMAKE_CURRENT_BINARY_DIR}/scene-capture-goldens")
add_test(NAME vellum.scene-capture-harness
    COMMAND vellum-scene-capture-harness-test checks
        "${CMAKE_CURRENT_BINARY_DIR}/scene-capture-helper-goldens"
        "${CMAKE_CURRENT_BINARY_DIR}/scene-capture-harness-evidence.json")
add_test(NAME vellum.scene-capture-harness.record
    COMMAND vellum-scene-capture-harness-test record
        "${_vellum_scene_capture_goldens}")
add_test(NAME vellum.scene-capture-harness.compare
    COMMAND vellum-scene-capture-harness-test compare
        "${_vellum_scene_capture_goldens}")
set_tests_properties(vellum.scene-capture-harness.record PROPERTIES
    FIXTURES_SETUP vellum_scene_capture_goldens)
set_tests_properties(vellum.scene-capture-harness.compare PROPERTIES
    FIXTURES_REQUIRED vellum_scene_capture_goldens)

add_executable(vellum-partial-present-test
    partial_present_test.cpp rectangle_batch_gpu_test.cpp)
target_link_libraries(vellum-partial-present-test PRIVATE
    vellum-scene-capture-harness)
set_target_properties(vellum-partial-present-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
# One test may take 300 seconds; all parts of this one together take longer.
add_test(NAME vellum.gpu.partial-present-frames
    COMMAND vellum-partial-present-test --part frames)
add_test(NAME vellum.gpu.partial-present-shadows
    COMMAND vellum-partial-present-test --part shadows)
add_test(NAME vellum.gpu.partial-present-groups
    COMMAND vellum-partial-present-test --part groups)
add_test(NAME vellum.gpu.partial-present-first-blends
    COMMAND vellum-partial-present-test --part first-blends)
add_test(NAME vellum.gpu.partial-present-other-blends
    COMMAND vellum-partial-present-test --part other-blends)
# The program fails if one of its parts is not registered above.
get_property(_vellum_partial_present_parts DIRECTORY PROPERTY TESTS)
list(FILTER _vellum_partial_present_parts INCLUDE REGEX "^vellum[.]gpu[.]partial-present-")
list(TRANSFORM _vellum_partial_present_parts REPLACE "^vellum[.]gpu[.]partial-present-" "")
list(JOIN _vellum_partial_present_parts " " _vellum_partial_present_parts)
target_compile_definitions(vellum-partial-present-test PRIVATE
    "VELLUM_PARTIAL_PRESENT_PARTS=\"${_vellum_partial_present_parts}\"")
# The rectangle-batch parity, eligibility and fallback checks run only
# under --rectangle-batches; without this registration CI never runs them.
add_test(NAME vellum.gpu.rectangle-batches
    COMMAND vellum-partial-present-test --rectangle-batches)
set_tests_properties(vellum.gpu.rectangle-batches PROPERTIES
    SKIP_RETURN_CODE 77)

add_executable(vellum-animation-gpu-test
    animation_gpu_test.cpp)
target_link_libraries(vellum-animation-gpu-test PRIVATE
    vellum-scene-capture-harness)
# The test reaches SkiaDawnSurfaceTestAccess and the animation rules, which
# are not installed.
target_include_directories(vellum-animation-gpu-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
set_target_properties(vellum-animation-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.animation
    COMMAND vellum-animation-gpu-test)

add_executable(vellum-gpu-test-environment-test
    gpu_test_environment_test.cpp)
target_link_libraries(vellum-gpu-test-environment-test PRIVATE
    vellum-scene-capture-harness)
target_include_directories(vellum-gpu-test-environment-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
set_target_properties(vellum-gpu-test-environment-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.test-environment
    COMMAND vellum-gpu-test-environment-test)
set_tests_properties(vellum.gpu.test-environment PROPERTIES
    SKIP_RETURN_CODE 77)

add_executable(vellum-frame-driver-gpu-test
    frame_driver_gpu_test.cpp)
target_link_libraries(vellum-frame-driver-gpu-test PRIVATE
    vellum-scene-capture-harness)
set_target_properties(vellum-frame-driver-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.frame-driver
    COMMAND vellum-frame-driver-gpu-test)
set_tests_properties(vellum.gpu.frame-driver PROPERTIES
    SKIP_RETURN_CODE 77)

add_executable(vellum-render-cache-gpu-test
    render_cache_gpu_test.cpp)
target_link_libraries(vellum-render-cache-gpu-test PRIVATE
    vellum-scene-capture-harness)
set_target_properties(vellum-render-cache-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.render-cache
    COMMAND vellum-render-cache-gpu-test)

add_executable(vellum-device-recovery-gpu-test
    device_recovery_gpu_test.cpp)
target_link_libraries(vellum-device-recovery-gpu-test PRIVATE
    vellum-scene-capture-harness)
set_target_properties(vellum-device-recovery-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.device-recovery
    COMMAND vellum-device-recovery-gpu-test)

add_executable(vellum-image-gpu-test
    image_gpu_test.cpp)
target_link_libraries(vellum-image-gpu-test PRIVATE
    vellum-scene-capture-harness)
target_compile_definitions(vellum-image-gpu-test PRIVATE
    VELLUM_CAPTURE_IMAGE_DIR="${CMAKE_CURRENT_SOURCE_DIR}/fixtures/images")
set_target_properties(vellum-image-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.image-node
    COMMAND vellum-image-gpu-test)

# Objective-C++ and QuartzCore: the native present path exists only on Apple.
if(APPLE)
    add_executable(vellum-partial-present-bench
        partial_present_bench.mm)
    target_link_libraries(vellum-partial-present-bench PRIVATE
        vellum-scene-capture-harness
        "-framework QuartzCore")
    set_target_properties(vellum-partial-present-bench PROPERTIES
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
    add_test(NAME vellum.gpu.partial-present-native
        COMMAND vellum-partial-present-bench --check-native)
    set_tests_properties(vellum.gpu.partial-present-native PROPERTIES
        SKIP_RETURN_CODE 77)
endif()

add_executable(vellum-layer-cache-gpu-test
    layer_cache_gpu_test.cpp)
target_link_libraries(vellum-layer-cache-gpu-test PRIVATE
    vellum-scene-capture-harness)
# The test reaches SkiaDawnSurfaceTestAccess, which is not installed.
target_include_directories(vellum-layer-cache-gpu-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
set_target_properties(vellum-layer-cache-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.layer-cache
    COMMAND vellum-layer-cache-gpu-test)
set_tests_properties(vellum.gpu.layer-cache PROPERTIES
    SKIP_RETURN_CODE 77)

add_executable(vellum-effect-gpu-test
    effect_gpu_test.cpp)
target_link_libraries(vellum-effect-gpu-test PRIVATE
    vellum-scene-capture-harness)
# The test reaches SkiaDawnSurfaceTestAccess, which is not installed.
target_include_directories(vellum-effect-gpu-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
set_target_properties(vellum-effect-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
# One test may take 300 seconds; all parts of this one together come close to it.
add_test(NAME vellum.gpu.effects-checks
    COMMAND vellum-effect-gpu-test --part checks)
add_test(NAME vellum.gpu.effects-filter-sweeps
    COMMAND vellum-effect-gpu-test --part filter-sweeps)
add_test(NAME vellum.gpu.effects-backdrop-sweeps
    COMMAND vellum-effect-gpu-test --part backdrop-sweeps)
set_tests_properties(vellum.gpu.effects-checks vellum.gpu.effects-filter-sweeps
    vellum.gpu.effects-backdrop-sweeps PROPERTIES
    SKIP_RETURN_CODE 77)
# The program fails if one of its parts is not registered above.
get_property(_vellum_effect_parts DIRECTORY PROPERTY TESTS)
list(FILTER _vellum_effect_parts INCLUDE REGEX "^vellum[.]gpu[.]effects-")
list(TRANSFORM _vellum_effect_parts REPLACE "^vellum[.]gpu[.]effects-" "")
list(JOIN _vellum_effect_parts " " _vellum_effect_parts)
target_compile_definitions(vellum-effect-gpu-test PRIVATE
    "VELLUM_EFFECT_PARTS=\"${_vellum_effect_parts}\"")

add_executable(vellum-layer-text-extent-test layer_text_extent_test.cpp)
target_link_libraries(vellum-layer-text-extent-test PRIVATE Vellum::Gpu)
target_include_directories(vellum-layer-text-extent-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
set_target_properties(vellum-layer-text-extent-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.layer-text-extent
    COMMAND vellum-layer-text-extent-test "${PROJECT_SOURCE_DIR}/assets/fonts")

# Vector assets: SVG fixtures imported through DesignIR and the authoring
# runtime, materialized and drawn on the GPU, with pixel oracles and damage
# sweeps. The same binary prints the canvas shell's plans for the browser
# oracle.
if(VELLUM_ENABLE_AUTHORING AND APPLE)
    add_executable(vellum-vector-asset-gpu-test vector_asset_gpu_test.cpp)
    target_link_libraries(vellum-vector-asset-gpu-test PRIVATE
        vellum-scene-capture-harness vellum-authoring)
    target_include_directories(vellum-vector-asset-gpu-test PRIVATE
        ${PROJECT_SOURCE_DIR}/authoring/src
        ${PROJECT_SOURCE_DIR}/web/src)
    target_compile_definitions(vellum-vector-asset-gpu-test PRIVATE
        VELLUM_VECTOR_FIXTURE_DIR="${PROJECT_SOURCE_DIR}/fixtures/vector-assets")
    set_target_properties(vellum-vector-asset-gpu-test PROPERTIES
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>;$<TARGET_FILE_DIR:vellum-authoring>")
    add_test(NAME vellum.gpu.vector-assets
        COMMAND vellum-vector-asset-gpu-test)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    add_test(NAME vellum.web.vector-canvas-oracle
        COMMAND "${Python3_EXECUTABLE}"
            "${PROJECT_SOURCE_DIR}/web/tests/run_vector_canvas_oracle.py"
            --plans "$<TARGET_FILE:vellum-vector-asset-gpu-test>"
            --shell "${PROJECT_SOURCE_DIR}/web/shell")
    set_tests_properties(vellum.web.vector-canvas-oracle PROPERTIES SKIP_RETURN_CODE 77)
    find_program(VELLUM_NODE_EXECUTABLE NAMES node)
    if(VELLUM_NODE_EXECUTABLE)
        add_test(NAME vellum.web.vector-canvas-builder
            COMMAND "${VELLUM_NODE_EXECUTABLE}"
                "${PROJECT_SOURCE_DIR}/web/tests/vector_canvas_builder_test.mjs")
    endif()
endif()
add_executable(vellum-text-layout-gpu-test
    text_layout_gpu_test.cpp)
target_link_libraries(vellum-text-layout-gpu-test PRIVATE
    vellum-scene-capture-harness)
# The test reaches SkiaDawnSurfaceTestAccess, which is not installed.
target_include_directories(vellum-text-layout-gpu-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
set_target_properties(vellum-text-layout-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.text-layout
    COMMAND vellum-text-layout-gpu-test)
set_tests_properties(vellum.gpu.text-layout PROPERTIES
    SKIP_RETURN_CODE 77)

add_executable(vellum-plot-gpu-test
    plot_gpu_test.cpp)
target_link_libraries(vellum-plot-gpu-test PRIVATE
    vellum-scene-capture-harness)
# The test reaches SkiaDawnSurfaceTestAccess and the plot hooks, which are not
# installed.
target_include_directories(vellum-plot-gpu-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
set_target_properties(vellum-plot-gpu-test PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
add_test(NAME vellum.gpu.plots
    COMMAND vellum-plot-gpu-test)
set_tests_properties(vellum.gpu.plots PROPERTIES
    SKIP_RETURN_CODE 77)

# Objective-C++ and QuartzCore, so Apple only (see the native bench above).
if(APPLE)
    add_executable(vellum-frame-debug-test
        frame_debug_test.mm)
    target_link_libraries(vellum-frame-debug-test PRIVATE
        vellum-scene-capture-harness
        "-framework QuartzCore")
    # The test reaches SkiaDawnSurfaceTestAccess, which is not installed.
    target_include_directories(vellum-frame-debug-test PRIVATE
        ${PROJECT_SOURCE_DIR}/graphics/src)
    set_target_properties(vellum-frame-debug-test PROPERTIES
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
    add_test(NAME vellum.gpu.frame-debug
        COMMAND vellum-frame-debug-test)
endif()

add_executable(vellum-portable-sha256-test portable_sha256_test.cpp)
target_link_libraries(vellum-portable-sha256-test PRIVATE vellum-scene-capture-harness)
target_include_directories(vellum-portable-sha256-test PRIVATE
    ${PROJECT_SOURCE_DIR}/graphics/src)
add_test(NAME vellum.gpu.portable-sha256
    COMMAND vellum-portable-sha256-test)
