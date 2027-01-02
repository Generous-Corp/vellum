# Tests of the transferred framework units, built in-tree against the mirror
# package libraries the SDK installs. The unit libraries carry only their
# installed include path, so the build tree's equivalents are added here: each
# unit's public include roots, the rendered build info and the pinned CHOC
# headers, the same set tools/mirror/VellumMirror.cmake installs.

# Set the default before creating targets so the helper and standalone tests
# use the same slices as the configured macOS build.
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    gpu_diagnostics_test.cpp)

# The Python fixture test at tools/test_first_frame_latency.py runs with the
# framework test suite so aggregation stays covered on every platform.
add_test(NAME vellum.framework.first-frame-latency-unit
    COMMAND "${Python3_EXECUTABLE}" "${PROJECT_SOURCE_DIR}/tools/test_first_frame_latency.py")
set_tests_properties(vellum.framework.first-frame-latency-unit PROPERTIES LABELS framework)

add_executable(vellum-framework-first-frame-latency-json-test first_frame_latency_json_test.cpp)
set_target_properties(vellum-framework-first-frame-latency-json-test PROPERTIES
    CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES first_frame_latency_json_test.cpp)
add_test(NAME vellum.framework.first-frame-latency-json
    COMMAND vellum-framework-first-frame-latency-json-test)
set_tests_properties(vellum.framework.first-frame-latency-json PROPERTIES LABELS framework)

if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
    set(CMAKE_OSX_ARCHITECTURES arm64)
elseif(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND NOT CMAKE_OSX_ARCHITECTURES)
    set(CMAKE_OSX_ARCHITECTURES "${CMAKE_HOST_SYSTEM_PROCESSOR}")
endif()

set(_vellum_framework_test_includes
    ${_vellum_mirror_public_includes}
    "${VELLUM_MIRROR_BUILD_INFO_DIR}"
    "${VELLUM_MIRROR_CHOC_ROOT}")

# vellum_add_framework_test(<name> SOURCES <file>... UNITS <Vellum::Mirror target>... [ARGS <arg>...]
#                           [LAUNCHER <command> <arg>...])
# Builds one test executable and registers it as `vellum.framework.<name>`
# with the `framework` label. CTest runs it through LAUNCHER if there is one.
function(vellum_add_framework_test name)
    cmake_parse_arguments(PARSE_ARGV 1 _test "" "" "SOURCES;UNITS;ARGS;LAUNCHER")
    if(NOT _test_SOURCES OR NOT _test_UNITS)
        message(FATAL_ERROR "vellum_add_framework_test(${name}) needs SOURCES and UNITS")
    endif()
    set(_target "vellum-framework-${name}-test")
    add_executable("${_target}" ${_test_SOURCES})
    target_include_directories("${_target}" PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}" ${_vellum_framework_test_includes})
    target_link_libraries("${_target}" PRIVATE ${_test_UNITS})
    # A tracing build compiles every mirrored object with the trace switch, so a
    # test that includes framework headers must agree with it.
    if(TARGET vellum-tracing)
        target_link_libraries("${_target}" PRIVATE vellum-tracing)
    endif()
    set_target_properties("${_target}" PROPERTIES
        CXX_STANDARD 20
        CXX_STANDARD_REQUIRED ON
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
    set(_command "${_target}")
    if(_test_LAUNCHER)
        set(_command ${_test_LAUNCHER} "$<TARGET_FILE:${_target}>")
    endif()
    add_test(NAME "vellum.framework.${name}" COMMAND ${_command} ${_test_ARGS})
    set_tests_properties("vellum.framework.${name}" PROPERTIES LABELS framework)
    foreach(_source IN LISTS _test_SOURCES)
        get_filename_component(_source "${_source}" NAME)
        set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES "${_source}")
    endforeach()
endfunction()

# Compile the compute interface without creating a device or running an app.
add_executable(vellum-framework-gpu-compute-header-test
    gpu_compute_header_test.cpp)
target_include_directories(vellum-framework-gpu-compute-header-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/render/include")
set_target_properties(vellum-framework-gpu-compute-header-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    gpu_compute_header_test.cpp)
add_test(NAME vellum.framework.gpu-compute-header COMMAND vellum-framework-gpu-compute-header-test)
set_tests_properties(vellum.framework.gpu-compute-header PROPERTIES LABELS framework)

# Keep a public-header consumer independent from the mirrored implementation
# targets so missing standard-library includes fail at the package boundary.
add_executable(vellum-framework-web-view-header-consumer-test
    web_view_header_consumer_test.cpp)
target_include_directories(vellum-framework-web-view-header-consumer-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/view/include")
set_target_properties(vellum-framework-web-view-header-consumer-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON)
add_test(NAME vellum.framework.web-view-header-consumer
    COMMAND vellum-framework-web-view-header-consumer-test)
set_tests_properties(vellum.framework.web-view-header-consumer PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    web_view_header_consumer_test.cpp)

# Logging stays usable, unchanged, for a consumer that only includes the
# header and does not link the runtime library.
add_executable(vellum-framework-runtime-log-header-consumer-test
    runtime_log_header_consumer_test.cpp)
target_include_directories(vellum-framework-runtime-log-header-consumer-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/runtime/include"
    "${PROJECT_SOURCE_DIR}/framework/core/platform/include")
set_target_properties(vellum-framework-runtime-log-header-consumer-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON)
add_test(NAME vellum.framework.runtime-log-header-consumer
    COMMAND vellum-framework-runtime-log-header-consumer-test)
set_tests_properties(vellum.framework.runtime-log-header-consumer PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    runtime_log_header_consumer_test.cpp)

# vellum_add_direct_framework_test(<name> SOURCE <test> FRAMEWORK_SOURCES <framework/core/...>...
#                                  [LIBS <lib>...] [TIMEOUT <seconds>])
# A test that compiles framework sources itself, for code the mirror closures do
# not build on every host. It links vellum-tracing when that target exists, so a
# tracing build compiles those sources with the trace switch like every other
# framework object, and CMAKE_DL_LIBS for the dynamic loader.
function(vellum_add_direct_framework_test name)
    cmake_parse_arguments(PARSE_ARGV 1 _direct "" "SOURCE;TIMEOUT" "FRAMEWORK_SOURCES;LIBS")
    set(_target "vellum-framework-${name}-test")
    set(_sources "${_direct_SOURCE}")
    foreach(_framework_source IN LISTS _direct_FRAMEWORK_SOURCES)
        list(APPEND _sources "${PROJECT_SOURCE_DIR}/${_framework_source}")
    endforeach()
    add_executable(${_target} ${_sources})
    target_include_directories(${_target} PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}"
        "${PROJECT_SOURCE_DIR}/framework/core/platform/include"
        "${PROJECT_SOURCE_DIR}/framework/core/events/include"
        "${PROJECT_SOURCE_DIR}/framework/core/runtime/include"
        "${VELLUM_MIRROR_CHOC_ROOT}")
    set_target_properties(${_target} PROPERTIES CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON)
    target_link_libraries(${_target} PRIVATE ${CMAKE_DL_LIBS} ${_direct_LIBS})
    if(TARGET vellum-tracing)
        target_link_libraries(${_target} PRIVATE vellum-tracing)
    endif()
    add_test(NAME vellum.framework.${name} COMMAND ${_target})
    set_tests_properties(vellum.framework.${name} PROPERTIES LABELS framework)
    if(_direct_TIMEOUT)
        set_tests_properties(vellum.framework.${name} PROPERTIES TIMEOUT ${_direct_TIMEOUT})
    endif()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES "${_direct_SOURCE}")
endfunction()

# The binary-unique name is mirrored only for the Linux and Windows platform
# closures, so this test compiles it directly and runs on every host.
vellum_add_direct_framework_test(binary-unique-name
    SOURCE binary_unique_name_test.cpp
    FRAMEWORK_SOURCES framework/core/platform/src/binary_unique_name.cpp)

# Knob geometry validation is pure and shared by rendering and hit testing.
vellum_add_direct_framework_test(knob-layout
    SOURCE knob_layout_test.cpp)
target_include_directories(vellum-framework-knob-layout-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/view/include")
# Popup placement and focus decisions are pure arithmetic in popup_window.cpp.
vellum_add_direct_framework_test(popup-placement
    SOURCE popup_placement_test.cpp
    FRAMEWORK_SOURCES framework/core/platform/src/popup_window.cpp)

# The no-backend contracts of the non-Apple event stubs.
vellum_add_direct_framework_test(event-stubs-contract
    SOURCE event_stubs_contract_test.cpp
    FRAMEWORK_SOURCES framework/core/events/src/message_loop_pump_stub.cpp
                      framework/core/events/src/plugin_main_thread_stub.cpp)

# The no-popup stub needs a main-thread scope, which only the Apple backend
# provides in this tree.
if(APPLE AND NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    vellum_add_direct_framework_test(popup-window-stub
        SOURCE popup_window_stub_test.cpp
        FRAMEWORK_SOURCES framework/core/platform/src/popup_window_stub.cpp
                          framework/core/platform/src/main_thread.cpp
        LIBS "-framework CoreFoundation"
        TIMEOUT 30)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES popup_window_stub_test.cpp)
endif()

# File-drag validation and recorder delivery need a main-thread scope, which
# only the Apple backend provides in this tree; the stub drag backend stands in
# for the system drag.
if(APPLE AND NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    vellum_add_direct_framework_test(file-drag
        SOURCE file_drag_test.mm
        FRAMEWORK_SOURCES framework/core/platform/src/file_drag.cpp
                          framework/core/platform/src/file_drag_stub.cpp
                          framework/core/platform/src/main_thread.cpp
        LIBS "-framework CoreFoundation"
        TIMEOUT 30)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES file_drag_test.mm)
endif()
# MIDI controller decoding, learn classification and takeover: pure functions
# over raw bytes, from the state headers the foundation unit carries.
vellum_add_framework_test(midi-learn-decode
    SOURCES midi_learn_decode_test.cpp
    UNITS Vellum::MirrorFoundation)

# The preset program map is pure data. Its source is mirrored only for the
# Linux and Windows state closures, so this test compiles it directly and runs
# on every host.
add_executable(vellum-framework-preset-program-map-test
    preset_program_map_test.cpp
    "${PROJECT_SOURCE_DIR}/framework/core/state/src/preset_program_map.cpp")
target_include_directories(vellum-framework-preset-program-map-test PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${PROJECT_SOURCE_DIR}/framework/core/state/include"
    "${VELLUM_MIRROR_CHOC_ROOT}")
# It compiles a framework source, so a tracing build compiles it with the trace
# switch like every other framework object.
if(TARGET vellum-tracing)
    target_link_libraries(vellum-framework-preset-program-map-test PRIVATE vellum-tracing)
endif()
set_target_properties(vellum-framework-preset-program-map-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON)
add_test(NAME vellum.framework.preset-program-map
    COMMAND vellum-framework-preset-program-map-test)
set_tests_properties(vellum.framework.preset-program-map PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    preset_program_map_test.cpp)

# The preset metadata store merges edits made by other instances of the same
# file. It compiles here directly: the macOS unit library does not carry it.
add_executable(vellum-framework-preset-metadata-store-test
    preset_metadata_store_test.cpp
    "${PROJECT_SOURCE_DIR}/framework/core/state/src/preset_metadata_store.cpp")
target_include_directories(vellum-framework-preset-metadata-store-test PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${PROJECT_SOURCE_DIR}/framework/core/state/include"
    "${VELLUM_MIRROR_CHOC_ROOT}")
if(TARGET vellum-tracing)
    target_link_libraries(vellum-framework-preset-metadata-store-test PRIVATE vellum-tracing)
endif()
set_target_properties(vellum-framework-preset-metadata-store-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON)
add_test(NAME vellum.framework.preset-metadata-store
    COMMAND vellum-framework-preset-metadata-store-test)
set_tests_properties(vellum.framework.preset-metadata-store PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    preset_metadata_store_test.cpp)

# The XML properties file compiles here directly, with the durable file
# replacement and the vendored parser it reads through.
add_executable(vellum-framework-xml-properties-file-backup-test
    xml_properties_file_backup_test.cpp
    "${PROJECT_SOURCE_DIR}/framework/core/state/src/xml_properties_file.cpp"
    "${PROJECT_SOURCE_DIR}/framework/core/runtime/src/durable_file_replacement.cpp"
    "${PROJECT_SOURCE_DIR}/framework/external/pugixml/pugixml.cpp")
target_include_directories(vellum-framework-xml-properties-file-backup-test PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${PROJECT_SOURCE_DIR}/framework/core/state/include"
    "${PROJECT_SOURCE_DIR}/framework/core/runtime/include"
    "${PROJECT_SOURCE_DIR}/framework/external/pugixml")
set_target_properties(vellum-framework-xml-properties-file-backup-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON)
if(TARGET vellum-tracing)
    target_link_libraries(vellum-framework-xml-properties-file-backup-test PRIVATE vellum-tracing)
endif()
add_test(NAME vellum.framework.xml-properties-file-backup
    COMMAND vellum-framework-xml-properties-file-backup-test)
set_tests_properties(vellum.framework.xml-properties-file-backup PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    xml_properties_file_backup_test.cpp)

# The scripted-UI capability model and the autocap scanner over the runtime
# headers the foundation unit carries.
vellum_add_framework_test(reload-capabilities
    SOURCES reload_capabilities_test.cpp
    UNITS Vellum::MirrorFoundation)
vellum_add_framework_test(reload-autocaps
    SOURCES reload_autocaps_test.cpp
    UNITS Vellum::MirrorFoundation)

# The plug-in instance hook registry compiles its own source: it is mirrored
# only for the Linux and Windows closures.
add_executable(vellum-framework-plugin-instance-hooks-test
    plugin_instance_hooks_test.cpp
    "${PROJECT_SOURCE_DIR}/framework/core/runtime/src/plugin_instance_hooks.cpp")
target_include_directories(vellum-framework-plugin-instance-hooks-test PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${PROJECT_SOURCE_DIR}/framework/core/runtime/include"
    "${PROJECT_SOURCE_DIR}/framework/core/runtime/src")
set_target_properties(vellum-framework-plugin-instance-hooks-test PROPERTIES
    CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON)
if(TARGET vellum-tracing)
    target_link_libraries(vellum-framework-plugin-instance-hooks-test PRIVATE vellum-tracing)
endif()
add_test(NAME vellum.framework.plugin-instance-hooks
    COMMAND vellum-framework-plugin-instance-hooks-test)
set_tests_properties(vellum.framework.plugin-instance-hooks PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES plugin_instance_hooks_test.cpp)

# HTTP connections that drop, answers that arrive early, and uploads that wait
# for the server. The two client sources compile here directly, because the tests
# need the private entry points that replace the trusted certificates. macOS only.
foreach(_http_test IN ITEMS reset early-answer expect)
    string(REPLACE "-" "_" _http_source "http_${_http_test}_test.cpp")
    if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET mbedtls)
        vellum_add_direct_framework_test(http-${_http_test}
            SOURCE ${_http_source}
            FRAMEWORK_SOURCES
                framework/core/runtime/src/http.cpp
                framework/core/runtime/src/model_download.cpp
            LIBS mbedtls mbedx509 mbedcrypto "-framework Security" "-framework CoreFoundation"
            TIMEOUT 180)
        target_include_directories(vellum-framework-http-${_http_test}-test PRIVATE
            "${PROJECT_SOURCE_DIR}/framework/core/runtime/src"
            "${PROJECT_SOURCE_DIR}/framework/external/cpp-httplib")
        target_compile_definitions(vellum-framework-http-${_http_test}-test PRIVATE
            CPPHTTPLIB_MBEDTLS_SUPPORT)
    else()
        set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES ${_http_source})
    endif()
endforeach()

# The offscreen switch's header is dependency-free; this test also proves ctest
# sets VELLUM_TEST_OFFSCREEN for every registered test.
add_executable(vellum-framework-test-visibility-test test_visibility_test.cpp)
target_include_directories(vellum-framework-test-visibility-test PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${PROJECT_SOURCE_DIR}/framework/core/platform/include")
set_target_properties(vellum-framework-test-visibility-test PROPERTIES
    CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON)
add_test(NAME vellum.framework.test-visibility COMMAND vellum-framework-test-visibility-test)
set_tests_properties(vellum.framework.test-visibility PROPERTIES
    LABELS framework SKIP_RETURN_CODE 77)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES test_visibility_test.cpp)


# The interaction tracker and router, over the runtime headers the foundation
# unit carries.
vellum_add_framework_test(interaction-router
    SOURCES interaction_router_test.cpp
    UNITS Vellum::MirrorFoundation)

# Exercise the non-macOS stub on every test host without linking the native
# view library, whose detector would otherwise mask a missing stub symbol.
add_executable(vellum-framework-web-view-backend-stub-test
    web_view_backend_stub_test.cpp
    "${PROJECT_SOURCE_DIR}/framework/core/view/src/web_view_backend_stub.cpp")
target_include_directories(vellum-framework-web-view-backend-stub-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/view/include")
# It compiles a framework source, so a tracing build compiles it with the trace
# switch like every other framework object.
if(TARGET vellum-tracing)
    target_link_libraries(vellum-framework-web-view-backend-stub-test PRIVATE vellum-tracing)
endif()
set_target_properties(vellum-framework-web-view-backend-stub-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON)
add_test(NAME vellum.framework.web-view-backend-stub
    COMMAND vellum-framework-web-view-backend-stub-test)
set_tests_properties(vellum.framework.web-view-backend-stub PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    web_view_backend_stub_test.cpp)

# MIDI-learn persistence is pure data. Its source ships in the Linux and Windows
# state-core library, so there the test links the library and holds no copy of
# the source: it fails to link if the library drops the codec. macOS mirrors no
# such source, so the test compiles the codec directly and runs on every host.
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" OR CMAKE_SYSTEM_NAME STREQUAL "iOS")
    add_executable(vellum-framework-midi-learn-persistence-test
        midi_learn_persistence_test.cpp
        "${PROJECT_SOURCE_DIR}/framework/core/state/src/midi_learn_persistence.cpp")
    target_include_directories(vellum-framework-midi-learn-persistence-test PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}"
        "${PROJECT_SOURCE_DIR}/framework/core/state/include"
        "${VELLUM_MIRROR_CHOC_ROOT}")
    # It compiles a framework source, so a tracing build compiles it with the trace
    # switch like every other framework object.
    if(TARGET vellum-tracing)
        target_link_libraries(vellum-framework-midi-learn-persistence-test PRIVATE vellum-tracing)
    endif()
    set_target_properties(vellum-framework-midi-learn-persistence-test PROPERTIES
        CXX_STANDARD 20
        CXX_STANDARD_REQUIRED ON)
    add_test(NAME vellum.framework.midi-learn-persistence
        COMMAND vellum-framework-midi-learn-persistence-test)
    set_tests_properties(vellum.framework.midi-learn-persistence PROPERTIES LABELS framework)
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        midi_learn_persistence_test.cpp)
else()
    vellum_add_framework_test(midi-learn-persistence
        SOURCES midi_learn_persistence_test.cpp
        UNITS Vellum::MirrorState_core)
    # The library must define the codec and the test must leave it undefined, so
    # the link above is what supplies it. Without nm (an MSVC toolchain) the link
    # itself is the check.
    if(CMAKE_NM)
        add_test(NAME vellum.framework.midi-learn-persistence-linkage
            COMMAND "${CMAKE_COMMAND}"
                "-DNM=${CMAKE_NM}"
                "-DLIBRARY=$<TARGET_FILE:Vellum::MirrorState_core>"
                "-DCONSUMER=$<TARGET_FILE:vellum-framework-midi-learn-persistence-test>"
                "-DSYMBOL=parse_midi_mappings"
                -P "${PROJECT_SOURCE_DIR}/cmake/CheckLibraryCarriesSymbol.cmake")
        set_tests_properties(vellum.framework.midi-learn-persistence-linkage
            PROPERTIES LABELS framework)
    endif()
endif()

# The routing policy test supplies parser operations without linking a canvas library.
add_executable(vellum-framework-font-container-route-test font_container_route_test.cpp)
target_include_directories(vellum-framework-font-container-route-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/view/include"
    "${PROJECT_SOURCE_DIR}/framework/core/canvas/include")
if(ANDROID)
    target_link_libraries(vellum-framework-font-container-route-test PRIVATE Vellum::MirrorCanvas)
    set_target_properties(vellum-framework-font-container-route-test PROPERTIES
        CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON)
endif()
add_test(NAME vellum.framework.font-container-route
    COMMAND vellum-framework-font-container-route-test)
set_tests_properties(vellum.framework.font-container-route PROPERTIES LABELS framework)
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES font_container_route_test.cpp)

vellum_add_framework_test(modifier-keys
    SOURCES modifier_keys_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(stationary-hover
    SOURCES stationary_hover_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(design-import-locale
    SOURCES design_import_locale_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(text-shaper-break-anywhere
    SOURCES text_shaper_break_anywhere_test.cpp
    UNITS Vellum::MirrorView_core)

# The press, motion and release routing the SDL window host runs, without a
# window.
vellum_add_framework_test(host-pointer-session
    SOURCES host_pointer_session_test.cpp
    UNITS Vellum::MirrorView_core)

# The Android host's touch routing, without Android.
vellum_add_framework_test(android-touch-router
    SOURCES android_touch_router_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(pointer-input
    SOURCES pointer_input_test.cpp
    UNITS Vellum::MirrorView_core)
vellum_add_framework_test(wheel-scroll
    SOURCES wheel_scroll_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(widget-bridge
    SOURCES widget_bridge_test.cpp
    UNITS Vellum::MirrorView_script)
# The sealed-font cases register a real face from the repository's fonts.
target_compile_definitions(vellum-framework-widget-bridge-test PRIVATE
    VELLUM_TEST_FONT_PATH="${PROJECT_SOURCE_DIR}/framework/external/fonts/Jost-Regular.ttf")

vellum_add_framework_test(gpu-surface-lease
    SOURCES gpu_surface_lease_test.cpp
    UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d)
# The test fakes a surface through the gpu_runtime header the render unit wraps.
target_include_directories(vellum-framework-gpu-surface-lease-test PRIVATE
    "${PROJECT_SOURCE_DIR}/gpu-runtime/include")

vellum_add_framework_test(render-surface-logic
    SOURCES render_surface_logic_test.cpp
    UNITS Vellum::MirrorRender_2d)
# gpu_surface.hpp wraps the gpu_runtime header.
target_include_directories(vellum-framework-render-surface-logic-test PRIVATE
    "${PROJECT_SOURCE_DIR}/gpu-runtime/include")

vellum_add_direct_framework_test(graphite-image-cache-key
    SOURCE graphite_image_cache_key_test.cpp)
target_include_directories(vellum-framework-graphite-image-cache-key-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/render/src")

# The render unit's runtime hooks name the GPU device layer's environment
# variables with Vellum's prefix.
# It calls gpu_runtime::runtime_options(), which only the gpu-runtime device
# layer (macOS) defines. APPLE is also true on iOS, so the guard names Darwin.
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    vellum_add_framework_test(gpu-environment-variables
        SOURCES gpu_environment_variables_test.cpp
        UNITS Vellum::MirrorRender_2d)
    target_include_directories(vellum-framework-gpu-environment-variables-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES gpu_environment_variables_test.cpp)
endif()

# SkpFrameCapture records a frame and serializes a .skp without a GPU.
vellum_add_framework_test(skp-capture
    SOURCES skp_capture_test.cpp
    UNITS Vellum::MirrorRender_2d)
# The PNG fixture comes from HeadlessSurface, whose header includes the device
# layer's.
target_include_directories(vellum-framework-skp-capture-test PRIVATE
    "${PROJECT_SOURCE_DIR}/gpu-runtime/include")

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    vellum_add_framework_test(canvas-raster-parity
        SOURCES canvas_raster_parity_test.cpp
        UNITS Vellum::MirrorView_core
        ARGS "${PROJECT_SOURCE_DIR}/fixtures/canvas/pulp-raster-parity.pam")
    target_include_directories(vellum-framework-canvas-raster-parity-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/render/src")
    # Keep this parity fixture on the public Canvas/screenshot seam; provider
    # archives do not export private Skia raster symbols to test executables.
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES canvas_raster_parity_test.cpp)
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    vellum_add_framework_test(screenshot-orientation
        SOURCES screenshot_orientation_test.mm
        UNITS Vellum::MirrorView_core)
    # The test decodes the encoded PNG with ImageIO.
    target_link_libraries(vellum-framework-screenshot-orientation-test PRIVATE
        "-framework ImageIO" "-framework CoreGraphics" "-framework Foundation")
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES screenshot_orientation_test.mm)
endif()

# The built-in Skia raster backend (screenshot_skia.cpp) is compiled on Linux and
# Windows; macOS has the CoreGraphics backend covered by screenshot-orientation.
# The test takes its target definitions from the view-core unit it links, so it
# fails when the closure leaves the backend out.
if(CMAKE_SYSTEM_NAME STREQUAL "Linux" OR WIN32)
    set(_screenshot_skia_args)
    if(NOT WIN32)
        list(APPEND _screenshot_skia_args ARGS "${CMAKE_CURRENT_BINARY_DIR}/screenshot-skia-fixtures")
    endif()
    vellum_add_framework_test(screenshot-skia
        SOURCES screenshot_skia_test.cpp
        UNITS Vellum::MirrorView_core
        ${_screenshot_skia_args})
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES screenshot_skia_test.cpp)
endif()

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    vellum_add_framework_test(text-button-measure
        SOURCES text_button_measure_test.cpp
        UNITS Vellum::MirrorView_core)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES text_button_measure_test.cpp)
endif()

vellum_add_framework_test(captured-text-baseline
    SOURCES captured_text_baseline_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(react-materialization
    SOURCES react_materialization_test.cpp
    UNITS Vellum::MirrorView_script)

vellum_add_framework_test(web-compat-react-shims
    SOURCES web_compat_react_shims_test.cpp
    UNITS Vellum::MirrorView_script)
# The re-evaluation case reads the shipped prelude source itself.
target_compile_definitions(vellum-framework-web-compat-react-shims-test PRIVATE
    VELLUM_TEST_DOM_OPS_PRELUDE_PATH="${PROJECT_SOURCE_DIR}/framework/core/view/js/web-compat-dom-ops.js")
vellum_add_framework_test(fader-parity
    SOURCES fader_parity_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import Vellum::MirrorCanvas)

vellum_add_framework_test(native-materializer-part1
    SOURCES native_materializer_part1_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import Vellum::MirrorCanvas)

# Document text cannot break out of generated code. Besides inspecting the
# generated text, the test runs each output through a real tool: node executes
# the JavaScript, the C++ compiler checks the baked C++ against the framework
# headers, and swiftc parses the Swift when the build found it. Node is
# required, since only executing the JavaScript catches a breakout within one
# line: without it the test fails, unless the build was configured with
# VELLUM_CODEGEN_NODE_OPTIONAL=ON, which skips the JavaScript execution for a
# machine without node. The tool runner is POSIX.
option(VELLUM_CODEGEN_NODE_OPTIONAL
    "Skip, rather than fail, the codegen-breakout JavaScript execution when node is missing" OFF)
if(UNIX)
    vellum_add_framework_test(codegen-breakout
        SOURCES codegen_breakout_test.cpp
        UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import)
    find_program(VELLUM_CODEGEN_NODE node)
    find_program(VELLUM_CODEGEN_SWIFTC swiftc)
    set(_codegen_cxx_args)
    if(CMAKE_OSX_SYSROOT)
        list(APPEND _codegen_cxx_args -isysroot "${CMAKE_OSX_SYSROOT}")
    endif()
    if(APPLE)
        list(APPEND _codegen_cxx_args -arch arm64)
    endif()
    foreach(_include IN LISTS _vellum_framework_test_includes)
        list(APPEND _codegen_cxx_args "-I${_include}")
    endforeach()
    string(JOIN "|" _codegen_cxx_args ${_codegen_cxx_args})
    # Every variable the test reads is set here, empty when unknown, so the
    # caller's environment cannot supply one.
    if(VELLUM_CODEGEN_NODE_OPTIONAL)
        set(_codegen_node_optional 1)
    else()
        set(_codegen_node_optional 0)
    endif()
    set(_codegen_node "")
    if(VELLUM_CODEGEN_NODE)
        set(_codegen_node "${VELLUM_CODEGEN_NODE}")
    endif()
    set(_codegen_swiftc "")
    if(VELLUM_CODEGEN_SWIFTC)
        set(_codegen_swiftc "${VELLUM_CODEGEN_SWIFTC}")
    endif()
    set(_codegen_environment
        "CODEGEN_CXX=${CMAKE_CXX_COMPILER}"
        "CODEGEN_CXX_ARGS=${_codegen_cxx_args}"
        "CODEGEN_SWIFTC=${_codegen_swiftc}"
        "CODEGEN_BREAKOUT_CASE=")
    set_tests_properties(vellum.framework.codegen-breakout PROPERTIES
        ENVIRONMENT "${_codegen_environment};CODEGEN_NODE=${_codegen_node};CODEGEN_NODE_OPTIONAL=${_codegen_node_optional}")

    # The required mode fails without node, and the optional mode skips: each
    # runs only the case that checks for node, with node removed.
    set(_codegen_node_case node_is_available_unless_the_build_made_it_optional)
    add_test(NAME vellum.framework.codegen-breakout-missing-node
        COMMAND vellum-framework-codegen-breakout-test)
    set_tests_properties(vellum.framework.codegen-breakout-missing-node PROPERTIES
        LABELS framework
        ENVIRONMENT "CODEGEN_NODE=;CODEGEN_NODE_OPTIONAL=0;CODEGEN_BREAKOUT_CASE=${_codegen_node_case}"
        PASS_REGULAR_EXPRESSION "node is required.*FAIL ${_codegen_node_case}\n1 cases, 1 failed")
    add_test(NAME vellum.framework.codegen-breakout-optional-node
        COMMAND vellum-framework-codegen-breakout-test)
    set_tests_properties(vellum.framework.codegen-breakout-optional-node PROPERTIES
        LABELS framework
        ENVIRONMENT "CODEGEN_NODE=;CODEGEN_NODE_OPTIONAL=1;CODEGEN_BREAKOUT_CASE=${_codegen_node_case}"
        PASS_REGULAR_EXPRESSION "SKIP: node is not available.*PASS ${_codegen_node_case}\n1 cases, 0 failed")
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES codegen_breakout_test.cpp)
endif()

vellum_add_framework_test(native-materializer-part2
    SOURCES native_materializer_part2_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import Vellum::MirrorCanvas)
vellum_add_framework_test(design-import-jsx-runtime
    SOURCES design_import_jsx_runtime_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import)

vellum_add_framework_test(design-import-react-runtime
    SOURCES design_import_react_runtime_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import)
target_compile_definitions(vellum-framework-design-import-react-runtime-test PRIVATE
    VELLUM_REACT_FIXTURE_DIR="${PROJECT_SOURCE_DIR}/fixtures/react-runtime")

vellum_add_framework_test(runtime-import-parsers
    SOURCES runtime_import_parsers_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import)
target_compile_definitions(vellum-framework-runtime-import-parsers-test PRIVATE
    VELLUM_REPO_ROOT="${PROJECT_SOURCE_DIR}")

# Stitch transport-bar parity gate: normalized layout IR and a headless Skia
# raster against references produced by the same pipeline. The raster backend
# is Apple-only in this lane, like the other raster proofs above.
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    vellum_add_framework_test(stitch-transport-bar-parity
        SOURCES stitch_transport_bar_parity_test.cpp
        UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import Vellum::MirrorCanvas)
    target_compile_definitions(vellum-framework-stitch-transport-bar-parity-test PRIVATE
        VELLUM_REPO_ROOT="${PROJECT_SOURCE_DIR}")
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES stitch_transport_bar_parity_test.cpp)
endif()

vellum_add_framework_test(design-import-designmd
    SOURCES design_import_designmd_test.cpp
    UNITS Vellum::MirrorDesign_import)

# The race cases that need an atomic exchange run as their own entry, which
# exits 77 (skipped) where the filesystem has none, so a skip there never
# reports the deterministic cases as skipped.
# The test reads designs through openat-style descriptors and names POSIX
# headers (sys/stat.h, unistd.h), so it builds where the contained reader does.
if(NOT WIN32)
    set(_design_ir_assets_exchange_cases
        "a_directory_swapped_for_an_outward_symlink_is_never_read_through,renaming_the_design_directory_during_a_read_never_reads_outside,a_directory_moved_out_of_the_design_mid_read_is_never_read_through")
    vellum_add_framework_test(design-ir-assets
        SOURCES design_ir_assets_test.cpp
        UNITS Vellum::MirrorDesign_import
        ARGS --except "${_design_ir_assets_exchange_cases}")
    add_test(NAME vellum.framework.design-ir-assets-exchange
        COMMAND vellum-framework-design-ir-assets-test --cases "${_design_ir_assets_exchange_cases}")
    set_tests_properties(vellum.framework.design-ir-assets-exchange PROPERTIES
        LABELS framework SKIP_RETURN_CODE 77)
else()
    # Where it does not build (Windows), its source still counts as registered
    # for the check at the end of this file.
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        design_ir_assets_test.cpp)
endif()

# The contained asset reader compiled a second time, with its test seam, so a
# test can change the tree at an exact point inside one read. Only this test
# carries the seam; the check below proves the shipped library does not.
if(TARGET pulp-design-import AND (APPLE OR UNIX))
    # Each platform capability is its own entry, which exits 77 (skipped) where
    # that capability is missing, so a skip in one never reports the other's
    # passing cases as skipped: atomic exchange, a kernel that confines
    # lookups beneath a directory, and a case-insensitive volume.
    set(_containment_seam_exchange_cases
        "a_directory_exchanged_just_before_it_is_opened_is_refused,a_directory_moved_out_while_the_walk_holds_it_is_refused")
    set(_containment_seam_kernel_cases
        "an_outward_symlink_swapped_in_before_the_lookup_is_refused_by_the_kernel")
    set(_containment_seam_case_cases
        "a_design_spelled_in_another_case_is_still_read_beneath_itself")
    vellum_add_framework_test(design-asset-containment-seam
        SOURCES design_asset_containment_seam_test.cpp
        UNITS Vellum::MirrorDesign_import
        ARGS --except "${_containment_seam_exchange_cases},${_containment_seam_kernel_cases},${_containment_seam_case_cases}")
    add_test(NAME vellum.framework.design-asset-containment-seam-exchange
        COMMAND vellum-framework-design-asset-containment-seam-test
            --cases "${_containment_seam_exchange_cases}")
    add_test(NAME vellum.framework.design-asset-containment-seam-kernel
        COMMAND vellum-framework-design-asset-containment-seam-test
            --cases "${_containment_seam_kernel_cases}")
    add_test(NAME vellum.framework.design-asset-containment-seam-case-insensitive
        COMMAND vellum-framework-design-asset-containment-seam-test
            --cases "${_containment_seam_case_cases}")
    set_tests_properties(vellum.framework.design-asset-containment-seam-exchange
        vellum.framework.design-asset-containment-seam-kernel
        vellum.framework.design-asset-containment-seam-case-insensitive PROPERTIES
        LABELS framework SKIP_RETURN_CODE 77)
    # A selection with no value must fail, never fall through to every case.
    add_test(NAME vellum.framework.selection-without-names-fails
        COMMAND vellum-framework-design-asset-containment-seam-test --cases)
    set_tests_properties(vellum.framework.selection-without-names-fails PROPERTIES
        LABELS framework WILL_FAIL TRUE)
    # An empty or delimiter-only list names no case. With --except it must be
    # refused, not read as "except nothing" and run every case.
    add_test(NAME vellum.framework.selection-empty-except-list-fails
        COMMAND vellum-framework-design-asset-containment-seam-test --except "")
    add_test(NAME vellum.framework.selection-delimiter-only-except-list-fails
        COMMAND vellum-framework-design-asset-containment-seam-test --except ",,")
    set_tests_properties(vellum.framework.selection-empty-except-list-fails
        vellum.framework.selection-delimiter-only-except-list-fails PROPERTIES
        LABELS framework PASS_REGULAR_EXPRESSION "needs at least one case name")
    target_sources(vellum-framework-design-asset-containment-seam-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/view/src/design_import.cpp")
    target_include_directories(vellum-framework-design-asset-containment-seam-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/view/src"
        "$<TARGET_PROPERTY:pulp-design-import,INCLUDE_DIRECTORIES>")
    target_compile_definitions(vellum-framework-design-asset-containment-seam-test PRIVATE
        VELLUM_CONTAINMENT_TEST_SEAM=1
        "$<TARGET_PROPERTY:pulp-design-import,COMPILE_DEFINITIONS>"
        "$<TARGET_PROPERTY:pulp-design-import,INTERFACE_COMPILE_DEFINITIONS>")
    target_compile_options(vellum-framework-design-asset-containment-seam-test PRIVATE
        "$<TARGET_PROPERTY:pulp-design-import,COMPILE_OPTIONS>")

    # The seam must be provably absent wherever the seam test builds, so a
    # missing nm or library is a configure error rather than a skipped check.
    if(NOT CMAKE_NM OR NOT TARGET vellum-skia-dawn-provider)
        message(FATAL_ERROR "design-asset-containment-seam-absent needs CMAKE_NM and the "
            "vellum-skia-dawn-provider target")
    endif()
    add_test(NAME vellum.framework.design-asset-containment-seam-absent
        COMMAND "${CMAKE_COMMAND}"
            "-DNM=${CMAKE_NM}"
            "-DLIBRARIES=$<TARGET_FILE:vellum-skia-dawn-provider>;$<TARGET_FILE:pulp-design-import>"
            "-DSEAM_BUILD=$<TARGET_FILE:vellum-framework-design-asset-containment-seam-test>"
            -P "${PROJECT_SOURCE_DIR}/cmake/CheckContainmentSeamAbsent.cmake")
    set_tests_properties(vellum.framework.design-asset-containment-seam-absent
        PROPERTIES LABELS framework)
else()
    # Where the seam test does not build (Windows), its source still counts as
    # registered for the check at the end of this file.
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        design_asset_containment_seam_test.cpp)
endif()

vellum_add_framework_test(native-materializer-part3
    SOURCES native_materializer_part3_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import Vellum::MirrorCanvas)

vellum_add_framework_test(native-materializer-part4
    SOURCES native_materializer_part4_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorDesign_import Vellum::MirrorCanvas)
# The shipped-font containment cases copy a real face into the design.
target_compile_definitions(vellum-framework-native-materializer-part4-test PRIVATE
    VELLUM_TEST_FONT_PATH="${PROJECT_SOURCE_DIR}/framework/external/fonts/Jost-Regular.ttf")

vellum_add_framework_test(param-model-binding
    SOURCES param_model_binding_test.cpp
    UNITS Vellum::MirrorView_core Vellum::Value)

vellum_add_framework_test(knob-fine-drag
    SOURCES knob_fine_drag_test.cpp
    UNITS Vellum::MirrorView_core)

add_test(NAME vellum.framework.rgba-literals
    COMMAND "${Python3_EXECUTABLE}" -I "${PROJECT_SOURCE_DIR}/tools/test_rgba_literals.py")
set_tests_properties(vellum.framework.rgba-literals PROPERTIES LABELS framework)

vellum_add_framework_test(view-palette
    SOURCES view_palette_test.cpp
    UNITS Vellum::MirrorView_core Vellum::MirrorCanvas)

vellum_add_framework_test(shader-widget-placeholder
    SOURCES shader_widget_placeholder_test.cpp
    UNITS Vellum::MirrorView_core Vellum::MirrorCanvas)

# The view-script unit runs the sealed V8 provider (VELLUM_ENABLE_V8). Without
# V8 the same test is the control: it must still run to completion and fail
# exactly its eight V8 cases while its QuickJS case passes, which proves the
# checks see a build that does not link V8.
vellum_add_framework_test(v8-engine
    SOURCES v8_engine_test.cpp
    UNITS Vellum::MirrorView_script Vellum::MirrorCanvas)
if(VELLUM_ENABLE_V8)
    target_compile_definitions(vellum-framework-v8-engine-test PRIVATE
        VELLUM_TEST_EXPECTED_V8_VERSION="${VELLUM_V8_VERSION}")
else()
    set_tests_properties(vellum.framework.v8-engine PROPERTIES
        PASS_REGULAR_EXPRESSION "PASS quickjs_is_not_reported_as_v8\n.*9 cases, 8 failed")
endif()

# The Draco decoder is built in only with VELLUM_ENABLE_DRACO. The test expects
# the build's own answer, so a build without Draco is the control: it expects the
# stub and fails if a decode succeeds.
vellum_add_framework_test(draco-decoder
    SOURCES draco_decoder_test.cpp
    UNITS Vellum::MirrorRender_2d)
if(VELLUM_ENABLE_DRACO)
    target_compile_definitions(vellum-framework-draco-decoder-test PRIVATE VELLUM_TEST_EXPECT_DRACO=1)
else()
    target_compile_definitions(vellum-framework-draco-decoder-test PRIVATE VELLUM_TEST_EXPECT_DRACO=0)
endif()

# A GPU probe skips (exit 77) without a device, except in the GPU lane
# (VELLUM_REQUIRE_GPU=ON), where the same condition fails and a negative
# control forces it to prove the probe reports a failure, not a skip.
function(vellum_framework_gpu_probe name)
    set(_target "vellum-framework-${name}-test")
    if(VELLUM_REQUIRE_GPU)
        target_compile_definitions(${_target} PRIVATE VELLUM_REQUIRE_GPU_DEVICE=1)
        add_test(NAME vellum.framework.${name}-required-failure
            COMMAND "${CMAKE_COMMAND}"
                -DTEST_EXECUTABLE=$<TARGET_FILE:${_target}>
                -DTEST_ENVIRONMENT=VELLUM_TEST_FORCE_GPU_UNAVAILABLE=1
                -DEXPECTED_OUTPUT=FAIL
                -P "${PROJECT_SOURCE_DIR}/cmake/CheckRequiredGpuFailure.cmake")
        set_tests_properties(vellum.framework.${name}-required-failure
            PROPERTIES LABELS framework)
    else()
        set_tests_properties(vellum.framework.${name} PROPERTIES SKIP_RETURN_CODE 77)
    endif()
endfunction()

# The scripted WebGPU binding against a headless Dawn device (the Null
# adapter). The provider exports the gpu_runtime surface ABI, so these tests
# use Vellum::Gpu and keep the provider's Dawn copy process-wide. They need the
# GPU backend; each exits 77 and is skipped when no adapter is available.
# Pulp forwards the device layer to gpu-runtime on macOS only (tools/cmake/
# PulpGpuRuntime.cmake sets the gpu-runtime switch there), which is what makes
# vellum::render::GpuSurface the same type as gpu_runtime::GpuSurface. Linux
# and Windows compile Pulp's own device layer, so these tests, which hand a
# gpu_runtime surface to the framework, build only where the two are one type.
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET vellum-dawn-headers AND TARGET vellum-gpu)
    vellum_add_framework_test(webgpu-error-scopes
        SOURCES webgpu_error_scopes_test.cpp
        UNITS Vellum::MirrorView_script Vellum::MirrorRender_2d Vellum::DawnHeaders
               Vellum::Gpu)
    # The test builds a headless device through the surface's own header.
    target_include_directories(vellum-framework-webgpu-error-scopes-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    set_tests_properties(vellum.framework.webgpu-error-scopes PROPERTIES SKIP_RETURN_CODE 77)
    # The device layer's offscreen surface on a real Dawn device.
    vellum_add_framework_test(gpu-surface-device
        SOURCES gpu_surface_device_test.cpp
        UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
    target_include_directories(vellum-framework-gpu-surface-device-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    # In the GPU lane (VELLUM_REQUIRE_GPU=ON) a missing or broken device is a
    # failure, not a skip: the probe exits 1 instead of 77.
    if(VELLUM_REQUIRE_GPU)
        target_compile_definitions(vellum-framework-gpu-surface-device-test PRIVATE VELLUM_REQUIRE_GPU_DEVICE=1)
        add_test(NAME vellum.framework.gpu-surface-device-required-failure
            COMMAND "${CMAKE_COMMAND}"
                -DTEST_EXECUTABLE=$<TARGET_FILE:vellum-framework-gpu-surface-device-test>
                -DTEST_ENVIRONMENT=VELLUM_TEST_FORCE_DAWN_BOOTSTRAP_FAILURE=1
                -DEXPECTED_OUTPUT=FAIL
                -P "${PROJECT_SOURCE_DIR}/cmake/CheckRequiredGpuFailure.cmake")
        set_tests_properties(vellum.framework.gpu-surface-device-required-failure
            PROPERTIES LABELS framework)
    else()
        set_tests_properties(vellum.framework.gpu-surface-device PROPERTIES SKIP_RETURN_CODE 77)
    endif()
    # HeadlessSurface renders on a real device and reads the pixels back.
    vellum_add_framework_test(headless-surface-gpu
        SOURCES headless_surface_gpu_test.cpp
        UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
    set_tests_properties(vellum.framework.headless-surface-gpu PROPERTIES LABELS "framework;gui")
    target_include_directories(vellum-framework-headless-surface-gpu-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    # In the GPU lane (VELLUM_REQUIRE_GPU=ON) a missing or broken device is a
    # failure, not a skip: the probe exits 1 instead of 77.
    if(VELLUM_REQUIRE_GPU)
        target_compile_definitions(vellum-framework-headless-surface-gpu-test PRIVATE VELLUM_REQUIRE_GPU_DEVICE=1)
        add_test(NAME vellum.framework.headless-surface-gpu-required-failure
            COMMAND "${CMAKE_COMMAND}"
                -DTEST_EXECUTABLE=$<TARGET_FILE:vellum-framework-headless-surface-gpu-test>
                -DTEST_ENVIRONMENT=VELLUM_TEST_FORCE_HEADLESS_SURFACE_FAILURE=1
                -DEXPECTED_OUTPUT=FAIL
                -P "${PROJECT_SOURCE_DIR}/cmake/CheckRequiredGpuFailure.cmake")
        set_tests_properties(vellum.framework.headless-surface-gpu-required-failure
            PROPERTIES LABELS "framework;gui")
    else()
        set_tests_properties(vellum.framework.headless-surface-gpu PROPERTIES SKIP_RETURN_CODE 77)
    endif()
    # SkiaSurface frames, retained layers, the persistent scene and readback.
    vellum_add_framework_test(skia-surface-frames
        SOURCES skia_surface_frames_test.cpp
        UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
    target_include_directories(vellum-framework-skia-surface-frames-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/view/platform/ios"
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    vellum_framework_gpu_probe(skia-surface-frames)
    # Canvas path fills and strokes rasterized on the device and read back.
    vellum_add_framework_test(canvas-path-raster
        SOURCES canvas_path_raster_test.cpp
        UNITS Vellum::MirrorRender_2d Vellum::MirrorView_core Vellum::DawnHeaders Vellum::Gpu)
    target_include_directories(vellum-framework-canvas-path-raster-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    vellum_framework_gpu_probe(canvas-path-raster)
    # Pictures take the active blend mode, and restore() brings it back.
    vellum_add_framework_test(canvas-image-blend
        SOURCES canvas_image_blend_test.cpp
        UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
    target_include_directories(vellum-framework-canvas-image-blend-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    vellum_framework_gpu_probe(canvas-image-blend)
    # The glyph preblend every surface is created with, and that text agrees
    # across the surface, its retained layers and its scene target.
    vellum_add_framework_test(text-raster-policy
        SOURCES text_raster_policy_test.cpp
        UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
    target_include_directories(vellum-framework-text-raster-policy-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    target_compile_definitions(vellum-framework-text-raster-policy-test PRIVATE
        VELLUM_TEST_FONT_PATH="${PROJECT_SOURCE_DIR}/framework/external/fonts/JetBrainsMono-Regular.ttf")
    vellum_framework_gpu_probe(text-raster-policy)
    # The paragraph cache keeps a few sizes of one label across a live resize,
    # drops a dragged value's readouts, and empties when the last editor closes.
    vellum_add_framework_test(paragraph-cache-sizes
        SOURCES paragraph_cache_sizes_test.cpp
        UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
    target_include_directories(vellum-framework-paragraph-cache-sizes-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    target_compile_definitions(vellum-framework-paragraph-cache-sizes-test PRIVATE
        VELLUM_TEST_FONT_PATH="${PROJECT_SOURCE_DIR}/framework/external/fonts/JetBrainsMono-Regular.ttf")
    vellum_framework_gpu_probe(paragraph-cache-sizes)
    # Caller-supplied SkSL whose names match Graphite's own runtime-effect names.
    vellum_add_framework_test(runtime-effect-names-gpu
        SOURCES runtime_effect_names_gpu_test.cpp
        UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
    target_include_directories(vellum-framework-runtime-effect-names-gpu-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    vellum_framework_gpu_probe(runtime-effect-names-gpu)
    if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
        # The plug-in view host renders offscreen on request: no presentable
        # surface, and capture still works. Never placed in a window.
        vellum_add_framework_test(plugin-view-host-offscreen
            SOURCES plugin_view_host_offscreen_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-offscreen-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_link_libraries(vellum-framework-plugin-view-host-offscreen-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.plugin-view-host-offscreen PROPERTIES TIMEOUT 120)
        vellum_framework_gpu_probe(plugin-view-host-offscreen)
        # The first frame after attach, and a resize before any ordinary frame,
        # are presented with the Core Animation transaction. Never ordered in.
        vellum_add_framework_test(plugin-view-host-first-frame
            SOURCES plugin_view_host_first_frame_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-first-frame-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_link_libraries(vellum-framework-plugin-view-host-first-frame-test PRIVATE
            "-framework AppKit" "-framework QuartzCore")
        set_tests_properties(vellum.framework.plugin-view-host-first-frame PROPERTIES TIMEOUT 120)
        vellum_framework_gpu_probe(plugin-view-host-first-frame)
        vellum_add_framework_test(first-frame-latency
            SOURCES first_frame_latency_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorCanvas Vellum::MirrorRender_2d Vellum::Gpu)
        target_include_directories(vellum-framework-first-frame-latency-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_link_libraries(vellum-framework-first-frame-latency-test PRIVATE
            "-framework AppKit")
        if(VELLUM_REQUIRE_GPU)
            target_compile_definitions(vellum-framework-first-frame-latency-test PRIVATE
                VELLUM_REQUIRE_GPU_DEVICE=1)
        endif()
        set_tests_properties(vellum.framework.first-frame-latency PROPERTIES
            LABELS "framework;gui" TIMEOUT 120 SKIP_RETURN_CODE 77
            ENVIRONMENT
                "VELLUM_FIRST_FRAME_SAMPLE=${CMAKE_CURRENT_BINARY_DIR}/first-frame-latency.json;VELLUM_FIRST_FRAME_MODE=cache-disabled;VELLUM_DAWN_BLOB_CACHE=0;VELLUM_GPU_CACHE_DIR=off")
        if(VELLUM_REQUIRE_GPU)
            add_test(NAME vellum.framework.first-frame-latency-cpu-fallback
                COMMAND "${CMAKE_COMMAND}"
                    -DTEST_EXECUTABLE=$<TARGET_FILE:vellum-framework-first-frame-latency-test>
                    -DTEST_ENVIRONMENT=VELLUM_TEST_PLUGIN_GPU_INIT_FAILS=1
                    "-DEXPECTED_OUTPUT=editor has no GPU-backed surface"
                    -P "${PROJECT_SOURCE_DIR}/cmake/CheckRequiredGpuFailure.cmake")
            set_tests_properties(vellum.framework.first-frame-latency-cpu-fallback PROPERTIES
                LABELS "framework;gui" TIMEOUT 120
                ENVIRONMENT "VELLUM_FIRST_FRAME_SAMPLE=${CMAKE_CURRENT_BINARY_DIR}/first-frame-latency-cpu-fallback.json")
        endif()
        # An editor that asks for no GPU paints on the CPU, and a failed GPU
        # initialization falls back to it. One window at (-30000, -30000).
        vellum_add_framework_test(plugin-view-host-cpu-paint
            SOURCES plugin_view_host_cpu_paint_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-cpu-paint-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_link_libraries(vellum-framework-plugin-view-host-cpu-paint-test PRIVATE
            "-framework AppKit" "-framework QuartzCore" "-framework ImageIO")
        set_tests_properties(vellum.framework.plugin-view-host-cpu-paint PROPERTIES TIMEOUT 120)
        vellum_framework_gpu_probe(plugin-view-host-cpu-paint)
        if(VELLUM_REQUIRE_GPU)
            add_test(NAME vellum.framework.plugin-view-host-cpu-paint-reference-required-failure
                COMMAND "${CMAKE_COMMAND}"
                    -DTEST_EXECUTABLE=$<TARGET_FILE:vellum-framework-plugin-view-host-cpu-paint-test>
                    -DTEST_ENVIRONMENT=VELLUM_TEST_CPU_REFERENCE_GPU_FAILS=1
                    "-DEXPECTED_OUTPUT=FAIL no GPU for the reference frame"
                    -P "${PROJECT_SOURCE_DIR}/cmake/CheckRequiredGpuFailure.cmake")
            set_tests_properties(vellum.framework.plugin-view-host-cpu-paint-reference-required-failure
                PROPERTIES LABELS framework TIMEOUT 120)
        endif()
        # A plug-in editor's host view takes the first press in a non-key
        # window. The window is never ordered in.
        vellum_add_framework_test(plugin-view-host-first-mouse
            SOURCES plugin_view_host_first_mouse_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-first-mouse-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-first-mouse-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-first-mouse-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.plugin-view-host-first-mouse PROPERTIES TIMEOUT 60)
        vellum_framework_gpu_probe(plugin-view-host-first-mouse)
        # The editor trace slices: emitted by a tracing build (read back from
        # the trace file) and absent from an untraced one.
        vellum_add_framework_test(editor-trace-slices
            SOURCES editor_trace_slices_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-editor-trace-slices-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_link_libraries(vellum-framework-editor-trace-slices-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.editor-trace-slices PROPERTIES TIMEOUT 120)
        vellum_framework_gpu_probe(editor-trace-slices)
        # A presentable surface on a CAMetalLayer no window hosts: swapchain
        # configuration, the acquired texture's size, and fractional-scale readback.
        vellum_add_framework_test(gpu-surface-swapchain-macos
            SOURCES gpu_surface_swapchain_macos_test.mm
            UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-gpu-surface-swapchain-macos-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_link_libraries(vellum-framework-gpu-surface-swapchain-macos-test PRIVATE
            "-framework QuartzCore")
        set_tests_properties(vellum.framework.gpu-surface-swapchain-macos PROPERTIES TIMEOUT 120 LABELS "framework;gui")
        vellum_framework_gpu_probe(gpu-surface-swapchain-macos)
        # The GPU window host settles hover under a still pointer between a
        # frame's layout and its paint, and survives a hover callback that
        # destroys the host. The windows are hidden and never ordered in.
        vellum_add_framework_test(gpu-window-host-stationary-hover
            SOURCES gpu_window_host_stationary_hover_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-gpu-window-host-stationary-hover-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-gpu-window-host-stationary-hover-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-gpu-window-host-stationary-hover-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.gpu-window-host-stationary-hover PROPERTIES
            TIMEOUT 60)
        vellum_framework_gpu_probe(gpu-window-host-stationary-hover)
        # A view that repaints from its own paint() keeps animating in the GPU
        # window host, and an idle one stops. The window is never ordered in.
        vellum_add_framework_test(gpu-window-host-paint-request
            SOURCES gpu_window_host_paint_request_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-gpu-window-host-paint-request-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-gpu-window-host-paint-request-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-gpu-window-host-paint-request-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.gpu-window-host-paint-request PROPERTIES
            TIMEOUT 60 LABELS "framework;gui")
        vellum_framework_gpu_probe(gpu-window-host-paint-request)
        # A plug-in editor that repaints from its own paint() is painted one
        # queued frame per display refresh and never inside its own paint. The
        # window is never ordered in.
        vellum_add_framework_test(plugin-view-host-reentrant-paint
            SOURCES plugin_view_host_reentrant_paint_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-reentrant-paint-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-reentrant-paint-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-reentrant-paint-test PRIVATE
            "-framework AppKit" "-framework CoreVideo")
        set_tests_properties(vellum.framework.plugin-view-host-reentrant-paint PROPERTIES
            TIMEOUT 60)
        vellum_framework_gpu_probe(plugin-view-host-reentrant-paint)
        # A plug-in editor the host resizes live paints and presents once per
        # resize step. The window is never ordered in.
        vellum_add_framework_test(plugin-view-host-live-resize
            SOURCES plugin_view_host_live_resize_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-live-resize-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-live-resize-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-live-resize-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.plugin-view-host-live-resize PROPERTIES
            TIMEOUT 60)
        vellum_framework_gpu_probe(plugin-view-host-live-resize)
        # A click leaves a plug-in editor's frame rate where it was: an idle
        # editor paints nothing after it, and one the embedding ticks keeps its
        # rate. The window is never ordered in.
        vellum_add_framework_test(plugin-view-host-idle-after-click
            SOURCES plugin_view_host_idle_after_click_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-idle-after-click-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-idle-after-click-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-idle-after-click-test PRIVATE
            "-framework AppKit" "-framework CoreVideo")
        set_tests_properties(vellum.framework.plugin-view-host-idle-after-click PROPERTIES
            TIMEOUT 60)
        vellum_framework_gpu_probe(plugin-view-host-idle-after-click)
        # A plug-in editor with a FrameClock subscriber is driven by a display
        # link: subscribers tick once per refresh, a second repaint source adds
        # no frames, and a static editor presents nothing. The window is never
        # ordered in.
        vellum_add_framework_test(plugin-view-host-frame-driver
            SOURCES plugin_view_host_frame_driver_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-frame-driver-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-frame-driver-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-frame-driver-test PRIVATE
            "-framework AppKit" "-framework CoreVideo")
        # A host whose link stopped waits out each case's deadline before it
        # fails; the timeout leaves room for that so the failures are reported.
        # Freed memory is scribbled, so a host read after a callback closed it
        # crashes instead of reading what it held.
        set_tests_properties(vellum.framework.plugin-view-host-frame-driver PROPERTIES
            TIMEOUT 120
            ENVIRONMENT "MallocScribble=1")
        vellum_framework_gpu_probe(plugin-view-host-frame-driver)
        # A closed editor releases its view and CAMetalLayer, across reopens.
        # The window is never ordered in.
        vellum_add_framework_test(plugin-view-host-teardown
            SOURCES plugin_view_host_teardown_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-teardown-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-teardown-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-teardown-test PRIVATE
            "-framework AppKit" "-framework Metal" "-framework QuartzCore")
        set_tests_properties(vellum.framework.plugin-view-host-teardown PROPERTIES
            TIMEOUT 60)
        vellum_framework_gpu_probe(plugin-view-host-teardown)
        # A pointer move over a plug-in editor asks its host for a frame without
        # marking the view for AppKit's display pass. The window is never
        # ordered in.
        vellum_add_framework_test(plugin-view-host-pointer-move
            SOURCES plugin_view_host_pointer_move_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-pointer-move-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-pointer-move-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-pointer-move-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.plugin-view-host-pointer-move PROPERTIES
            TIMEOUT 60)
        vellum_framework_gpu_probe(plugin-view-host-pointer-move)
        # Deferred overlays in a plug-in editor's frames, read back from
        # capture. The window is never ordered in.
        vellum_add_framework_test(plugin-view-host-overlay-paint
            SOURCES plugin_view_host_overlay_paint_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d Vellum::DawnHeaders Vellum::Gpu)
        target_include_directories(vellum-framework-plugin-view-host-overlay-paint-test PRIVATE
            "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
        target_compile_options(vellum-framework-plugin-view-host-overlay-paint-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-overlay-paint-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.plugin-view-host-overlay-paint PROPERTIES
            TIMEOUT 120)
        vellum_framework_gpu_probe(plugin-view-host-overlay-paint)
        # Synthetic file and text drags onto a plug-in editor's view, including
        # a drop handler that closes the editor; freed memory is scribbled so
        # a read after the close crashes. The window is never ordered in.
        vellum_add_framework_test(plugin-view-host-file-drop
            SOURCES plugin_view_host_file_drop_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d)
        target_compile_options(vellum-framework-plugin-view-host-file-drop-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-file-drop-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.plugin-view-host-file-drop PROPERTIES
            TIMEOUT 60
            ENVIRONMENT "MallocScribble=1")

        # Dragging a file out of a plug-in editor. AppKit's drag session is
        # replaced, so nothing is dragged on screen.
        vellum_add_framework_test(plugin-view-host-file-drag-out
            SOURCES plugin_view_host_file_drag_out_test.mm
            UNITS Vellum::MirrorView_core Vellum::MirrorRender_2d)
        target_compile_options(vellum-framework-plugin-view-host-file-drag-out-test PRIVATE -fobjc-arc)
        target_link_libraries(vellum-framework-plugin-view-host-file-drag-out-test PRIVATE
            "-framework AppKit")
        set_tests_properties(vellum.framework.plugin-view-host-file-drag-out PROPERTIES
            TIMEOUT 120
            ENVIRONMENT "MallocScribble=1")
    else()
        set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
            "gpu_surface_swapchain_macos_test.mm" "plugin_view_host_offscreen_test.mm"
            "gpu_window_host_stationary_hover_test.mm" "plugin_view_host_first_frame_test.mm"
            "first_frame_latency_test.mm"
            "plugin_view_host_cpu_paint_test.mm"
            "plugin_view_host_first_mouse_test.mm"
            "gpu_window_host_paint_request_test.mm" "plugin_view_host_reentrant_paint_test.mm"
            "plugin_view_host_live_resize_test.mm"
            "plugin_view_host_idle_after_click_test.mm" "editor_trace_slices_test.mm"
            "plugin_view_host_frame_driver_test.mm" "plugin_view_host_teardown_test.mm" "plugin_view_host_pointer_move_test.mm"
            "plugin_view_host_overlay_paint_test.mm"
            "plugin_view_host_file_drop_test.mm"
            "plugin_view_host_file_drag_out_test.mm")
    endif()
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "gpu_surface_swapchain_macos_test.mm" "plugin_view_host_offscreen_test.mm"
        "gpu_window_host_stationary_hover_test.mm" "plugin_view_host_first_frame_test.mm"
        "first_frame_latency_test.mm"
            "plugin_view_host_cpu_paint_test.mm"
        "plugin_view_host_first_mouse_test.mm"
        "gpu_window_host_paint_request_test.mm" "plugin_view_host_reentrant_paint_test.mm"
        "plugin_view_host_live_resize_test.mm"
        "plugin_view_host_idle_after_click_test.mm" "editor_trace_slices_test.mm"
        "plugin_view_host_frame_driver_test.mm" "plugin_view_host_teardown_test.mm" "plugin_view_host_pointer_move_test.mm"
            "plugin_view_host_overlay_paint_test.mm"
            "plugin_view_host_file_drop_test.mm"
            "plugin_view_host_file_drag_out_test.mm")
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "runtime_effect_names_gpu_test.cpp")
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "text_raster_policy_test.cpp" "paragraph_cache_sizes_test.cpp")
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "canvas_path_raster_test.cpp" "canvas_image_blend_test.cpp")
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "skia_surface_frames_test.cpp")
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "gpu_surface_device_test.cpp")
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "headless_surface_gpu_test.cpp")
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "webgpu_error_scopes_test.cpp")
endif()

# The Three.js bridge tests run the pinned payload (VELLUM_THREEJS_DIR) on V8,
# which they need: QuickJS cannot parse the builds. Module loading needs no
# device. The scene test checks behaviour on any adapter, falling back to
# Dawn's Null adapter; the render test reads pixels back and exits 77 (skipped)
# without a rendering adapter.
set(_vellum_threejs_tests threejs_modules_test.cpp threejs_scene_test.cpp threejs_render_test.cpp)
if(VELLUM_ENABLE_V8)
    vellum_add_framework_test(threejs-modules
        SOURCES threejs_modules_test.cpp
        UNITS Vellum::MirrorView_script)
    target_compile_definitions(vellum-framework-threejs-modules-test PRIVATE
        VELLUM_TEST_THREEJS_DIR="${VELLUM_THREEJS_DIR}")
    if(TARGET vellum-dawn-headers AND TARGET vellum-gpu)
        foreach(_vellum_threejs_name IN ITEMS scene render)
            set(_vellum_threejs_target "vellum-framework-threejs-${_vellum_threejs_name}-test")
            vellum_add_framework_test(threejs-${_vellum_threejs_name}
                SOURCES threejs_${_vellum_threejs_name}_test.cpp
                UNITS Vellum::MirrorView_script Vellum::MirrorRender_2d Vellum::DawnHeaders
                       Vellum::Gpu)
            target_include_directories("${_vellum_threejs_target}" PRIVATE
                "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
            target_compile_definitions("${_vellum_threejs_target}" PRIVATE
                VELLUM_TEST_THREEJS_DIR="${VELLUM_THREEJS_DIR}")
            set_tests_properties(vellum.framework.threejs-${_vellum_threejs_name} PROPERTIES
                SKIP_RETURN_CODE 77)
        endforeach()
    else()
        set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
            threejs_scene_test.cpp threejs_render_test.cpp)
    endif()
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES ${_vellum_threejs_tests})
endif()

vellum_add_framework_test(gpu-capabilities
    SOURCES gpu_capabilities_test.cpp
    UNITS Vellum::MirrorRender_2d)

# Several draws in one scripted WebGPU render pass, read back through Skia on a
# real Dawn adapter. The test uses Vellum::Gpu so the headless surface and the
# mirrored renderer share the provider's Dawn image, and exits 77 (skipped)
# without a rendering adapter.
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET vellum-dawn-headers AND TARGET vellum-gpu)
    vellum_add_framework_test(webgpu-multi-draw
        SOURCES webgpu_multi_draw_test.cpp
        UNITS Vellum::MirrorView_script Vellum::MirrorRender_2d Vellum::DawnHeaders
               Vellum::Gpu)
    target_include_directories(vellum-framework-webgpu-multi-draw-test PRIVATE
        "${PROJECT_SOURCE_DIR}/gpu-runtime/include")
    set_tests_properties(vellum.framework.webgpu-multi-draw PROPERTIES SKIP_RETURN_CODE 77)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES webgpu_multi_draw_test.cpp)
endif()

# The framework's own Dawn surface, which Windows and Linux ship. On macOS the
# mirror uses gpu-runtime's surface instead, so the test compiles the
# framework's sources itself, with its own Dawn, and never loads the provider.
# Elsewhere it uses the mirrored libraries and SkiaSurface on top.
if(TARGET VellumGpuRuntime::Dawn AND
   (CMAKE_SYSTEM_NAME STREQUAL "Darwin" OR CMAKE_SYSTEM_NAME STREQUAL "Linux" OR WIN32))
    if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
        set(_vellum_render_src "${PROJECT_SOURCE_DIR}/framework/core/render/src")
        add_executable(vellum-framework-dawn-surface-errors-test
            dawn_surface_errors_test.cpp
            "${_vellum_render_src}/gpu_surface_dawn.cpp"
            "${_vellum_render_src}/gpu_diagnostics.cpp"
            "${_vellum_render_src}/gpu_proc_installer.cpp"
            "${_vellum_render_src}/gpu_proc_installer_native.cpp"
            "${_vellum_render_src}/gpu_startup_report.cpp")
        # Not LANGUAGE OBJCXX: a project that does not enable it reads this file too.
        set_source_files_properties(dawn_surface_errors_test.cpp PROPERTIES
            COMPILE_OPTIONS "-xobjective-c++;-fobjc-arc")
        target_include_directories(vellum-framework-dawn-surface-errors-test PRIVATE
            "${CMAKE_CURRENT_SOURCE_DIR}" ${_vellum_framework_test_includes})
        target_compile_definitions(vellum-framework-dawn-surface-errors-test PRIVATE
            VELLUM_GPU_RUNTIME=0 VELLUM_HAS_DAWN=1)
        # Not the diagnostics, which would then need Skia's log handler.
        set_source_files_properties("${_vellum_render_src}/gpu_surface_dawn.cpp"
            PROPERTIES COMPILE_DEFINITIONS VELLUM_HAS_SKIA=1)
        target_link_libraries(vellum-framework-dawn-surface-errors-test PRIVATE
            VellumGpuRuntime::Dawn "-framework QuartzCore")
        set_target_properties(vellum-framework-dawn-surface-errors-test PROPERTIES
            CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON
            MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})
        if(TARGET vellum-tracing)
            target_link_libraries(vellum-framework-dawn-surface-errors-test PRIVATE vellum-tracing)
        endif()
        add_test(NAME vellum.framework.dawn-surface-errors
            COMMAND vellum-framework-dawn-surface-errors-test)
        set_tests_properties(vellum.framework.dawn-surface-errors PROPERTIES LABELS framework)
        set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES dawn_surface_errors_test.cpp)
    else()
        vellum_add_framework_test(dawn-surface-errors
            SOURCES dawn_surface_errors_test.cpp
            UNITS Vellum::MirrorRender_2d Vellum::DawnHeaders)
        target_compile_definitions(vellum-framework-dawn-surface-errors-test PRIVATE
            VELLUM_TEST_SKIA_SURFACE=1)
    endif()
    if(VELLUM_REQUIRE_GPU)
        target_compile_definitions(vellum-framework-dawn-surface-errors-test PRIVATE
            VELLUM_REQUIRE_GPU_DEVICE=1)
    else()
        set_tests_properties(vellum.framework.dawn-surface-errors PROPERTIES SKIP_RETURN_CODE 77)
    endif()
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES dawn_surface_errors_test.cpp)
endif()

# The frame-level render pass manager is header-only; any render unit gives the
# test the include root.
vellum_add_framework_test(render-pass
    SOURCES render_pass_test.cpp
    UNITS Vellum::MirrorRender_2d)

# The WGSL validator behind vellum_add_wgsl_shaders(): it compiles each shader
# on Dawn's Null adapter. It compiles the render unit's WGSL helper and
# diagnostics itself and links the device layer directly, as the gpu-runtime
# device test does, so it never loads a second copy of the render unit. Nothing
# here installs it. It is a test-side executable, so its source carries the
# test file name and is recorded as registered for the check below.
add_executable(vellum-wgsl-validate wgsl_validate_test.cpp
    "${PROJECT_SOURCE_DIR}/framework/core/render/src/wgsl_compile.cpp"
    "${PROJECT_SOURCE_DIR}/framework/core/render/src/wgsl_diagnostics.cpp")
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES wgsl_validate_test.cpp)
target_include_directories(vellum-wgsl-validate PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/render/src" "${PROJECT_SOURCE_DIR}/gpu-runtime/include"
    ${_vellum_framework_test_includes})
# The compile definitions the render unit's sources are built with, so the
# helper sources compiled here see the same device layer.
target_compile_definitions(vellum-wgsl-validate PRIVATE
    "$<TARGET_PROPERTY:vellum-mirror-render-2d,INTERFACE_COMPILE_DEFINITIONS>")
if(WIN32)
    # The device layer is in the provider DLL and sees only a bootstrap
    # registered there, so the tool links no device library of its own.
    target_link_libraries(vellum-wgsl-validate PRIVATE Vellum::Gpu Vellum::DawnHeaders)
else()
    target_link_libraries(vellum-wgsl-validate PRIVATE VellumGpuRuntime::Device VellumGpuRuntime::Dawn)
endif()
if(NOT CMAKE_SYSTEM_NAME STREQUAL "Darwin" AND TARGET Vellum::MirrorGpu_device_api)
    # Linux and Windows compile Pulp's own device layer, which defines
    # vellum::render::GpuSurface::create_dawn() that the tool calls.
    target_link_libraries(vellum-wgsl-validate PRIVATE Vellum::MirrorGpu_device_api)
endif()
if(TARGET vellum-tracing)
    target_link_libraries(vellum-wgsl-validate PRIVATE vellum-tracing)
endif()
set_target_properties(vellum-wgsl-validate PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")

# Exit 77 means the host has no Null adapter, which ctest reports as a skip.
# The rejecting case passes only on exit 1 with the positioned diagnostic, so
# a skip can never read as a pass.
set(_vellum_wgsl_fixtures "${PROJECT_SOURCE_DIR}/fixtures/wgsl")
add_test(NAME vellum.framework.wgsl-validate-accepts-valid
    COMMAND vellum-wgsl-validate "${_vellum_wgsl_fixtures}/valid_fill.wgsl")
add_test(NAME vellum.framework.wgsl-validate-rejects-invalid
    COMMAND "${CMAKE_COMMAND}"
        "-DVALIDATOR=$<TARGET_FILE:vellum-wgsl-validate>"
        "-DSHADER=${_vellum_wgsl_fixtures}/invalid_identifier.wgsl"
        "-DEXPECT=invalid_identifier[.]wgsl:4:[0-9]+: error: .*colour"
        -P "${PROJECT_SOURCE_DIR}/cmake/CheckWgslRejects.cmake")
add_test(NAME vellum.framework.wgsl-validate-creates-stamp-dir
    COMMAND "${CMAKE_COMMAND}"
        "-DVALIDATOR=$<TARGET_FILE:vellum-wgsl-validate>"
        "-DSHADER=${_vellum_wgsl_fixtures}/valid_fill.wgsl"
        "-DWORK_DIR=${CMAKE_CURRENT_BINARY_DIR}/wgsl-stamp-dir-test"
        -P "${PROJECT_SOURCE_DIR}/cmake/CheckWgslStampDir.cmake")
set_tests_properties(vellum.framework.wgsl-validate-accepts-valid PROPERTIES
    SKIP_RETURN_CODE 77 LABELS "framework;wgsl" TIMEOUT 60)
set_tests_properties(vellum.framework.wgsl-validate-rejects-invalid PROPERTIES
    SKIP_REGULAR_EXPRESSION "WGSL was not validated"
    LABELS "framework;wgsl" TIMEOUT 60)
set_tests_properties(vellum.framework.wgsl-validate-creates-stamp-dir PROPERTIES
    SKIP_REGULAR_EXPRESSION "stamp written: skipped"
    LABELS "framework;wgsl" TIMEOUT 60)

# One native Perfetto session holding the framework's and the renderer's tracks
# (VELLUM_ENABLE_TRACING). It renders on a real surface and exits 77, a skip,
# when the host has no adapter.
if(VELLUM_ENABLE_TRACING AND TARGET vellum-scene-capture-harness)
    vellum_add_framework_test(native-trace
        SOURCES native_trace_test.cpp
        UNITS Vellum::MirrorFoundation Vellum::MirrorRender_2d vellum-scene-capture-harness)
    target_include_directories(vellum-framework-native-trace-test PRIVATE
        "${PROJECT_SOURCE_DIR}/graphics/tests")
    set_tests_properties(vellum.framework.native-trace PROPERTIES SKIP_RETURN_CODE 77)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "native_trace_test.cpp")
endif()

# An image other than the one holding the runtime unit traces through that
# image's Perfetto (VELLUM_ENABLE_TRACING): the provider on macOS, the
# foundation library elsewhere. The test executable links the foundation unit
# and nothing else that carries Perfetto, the way a plug-in's own objects do, so
# a dropped export fails its link. check_tracing.py also requires that it defines no
# Perfetto runtime of its own.
if(VELLUM_ENABLE_TRACING AND TARGET Vellum::MirrorFoundation)
    vellum_add_framework_test(trace-consumer
        SOURCES trace_consumer_test.cpp
        UNITS Vellum::MirrorFoundation)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        "trace_consumer_test.cpp")
endif()

vellum_add_framework_test(widget-bridge-param-model
    SOURCES widget_bridge_param_model_test.cpp
    UNITS Vellum::MirrorView_script Vellum::Value)

# Linux host tests: the SDL window host on an X server and the AT-SPI tree over
# a D-Bus session. They need the framework units compiled for Linux, so they
# register only there; their sources count as registered everywhere. Run them
# under `xvfb-run -a dbus-run-session -- ctest -L linux-host`: without a display
# or a session bus a case exits 77 and ctest reports a skip. Each has a control
# that must also pass (an unexported path, and a run with the resize and the
# click left out).
set(_vellum_linux_host_sources linux_atspi_tree_test.cpp linux_sdl_window_x11_test.cpp
    linux_plugin_view_host_x11_test.cpp linux_plugin_view_host_x11_accessibility_test.cpp
    linux_plugin_view_host_x11_pixels_test.cpp linux_plugin_view_host_x11_unload_test.cpp)
if(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND TARGET Vellum::MirrorView_core)
    find_package(X11 REQUIRED COMPONENTS Xfixes Xtst)
    vellum_add_framework_test(linux-atspi-tree
        SOURCES linux_atspi_tree_test.cpp
        UNITS Vellum::MirrorView_core)
    vellum_add_framework_test(linux-sdl-window-x11
        SOURCES linux_sdl_window_x11_test.cpp
        UNITS Vellum::MirrorView_core)
    vellum_add_framework_test(linux-plugin-view-host-x11
        SOURCES linux_plugin_view_host_x11_test.cpp
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-linux-plugin-view-host-x11-test PRIVATE
        X11::X11 X11::Xfixes X11::Xtst)
    # Plays the desktop's accessibility bus. An earlier test can have started the
    # real one on the session bus they share, so this test gets a bus of its own.
    # That bus names no service directory, so the real one cannot start there.
    set(_vellum_test_bus "${CMAKE_CURRENT_BINARY_DIR}/session_bus_without_services.conf")
    file(WRITE "${_vellum_test_bus}" [=[
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
]=])
    vellum_add_framework_test(linux-plugin-view-host-x11-accessibility
        SOURCES linux_plugin_view_host_x11_accessibility_test.cpp
        UNITS Vellum::MirrorView_core
        LAUNCHER dbus-run-session "--config-file=${_vellum_test_bus}" --)
    target_link_libraries(vellum-framework-linux-plugin-view-host-x11-accessibility-test PRIVATE
        X11::X11)
    # Loads the editor's library and lets go of it again, so it links none of it.
    vellum_add_framework_test(linux-plugin-view-host-x11-unload
        SOURCES linux_plugin_view_host_x11_unload_test.cpp
        UNITS Vellum::MirrorFoundation
        LAUNCHER dbus-run-session "--config-file=${_vellum_test_bus}" --
            "${CMAKE_COMMAND}" -E env "VELLUM_UNLOAD_LIBRARY=$<TARGET_FILE:vellum-skia-dawn-provider>")
    target_link_libraries(vellum-framework-linux-plugin-view-host-x11-unload-test PRIVATE
        X11::X11 ${CMAKE_DL_LIBS})
    # Its classes must have the library's layout.
    target_compile_definitions(vellum-framework-linux-plugin-view-host-x11-unload-test PRIVATE
        "$<TARGET_PROPERTY:Vellum::MirrorView_core,INTERFACE_COMPILE_DEFINITIONS>")
    # The test's own dlopen() refuses the pin, so the library must find it.
    set_target_properties(vellum-framework-linux-plugin-view-host-x11-unload-test PROPERTIES
        ENABLE_EXPORTS ON)
    # Reads the editor back from the DAW's window, so it needs a GPU.
    vellum_add_framework_test(linux-plugin-view-host-x11-pixels
        SOURCES linux_plugin_view_host_x11_pixels_test.cpp
        UNITS Vellum::MirrorView_core Vellum::DawnHeaders)
    target_link_libraries(vellum-framework-linux-plugin-view-host-x11-pixels-test PRIVATE X11::X11 X11::Xtst)
    vellum_framework_gpu_probe(linux-plugin-view-host-x11-pixels)
    set_tests_properties(vellum.framework.linux-plugin-view-host-x11-pixels PROPERTIES
        LABELS "framework;linux-host" TIMEOUT 120)
    target_link_libraries(vellum-framework-linux-sdl-window-x11-test PRIVATE X11::X11 X11::Xtst)
    add_test(NAME vellum.framework.linux-sdl-window-x11-control
        COMMAND vellum-framework-linux-sdl-window-x11-test --control)
    add_test(NAME vellum.framework.linux-sdl-window-x11-scaled
        COMMAND vellum-framework-linux-sdl-window-x11-test --scaled)
    set_tests_properties(vellum.framework.linux-sdl-window-x11-scaled PROPERTIES
        ENVIRONMENT "SDL_VIDEO_DRIVER=x11;SDL_VIDEO_X11_SCALING_FACTOR=2;SDL_RENDER_DRIVER=software"
        SKIP_RETURN_CODE 77 LABELS "framework;linux-host" RESOURCE_LOCK vellum-x11-display TIMEOUT 90)
    # The AT-SPI test's client call is bounded: a call that never returns ends the
    # process with a named failure instead of hanging. This control runs such a
    # call and passes only when the bound fires.
    add_test(NAME vellum.framework.linux-atspi-tree-hang-control
        COMMAND vellum-framework-linux-atspi-tree-test --control-hang)
    set_tests_properties(vellum.framework.linux-atspi-tree-hang-control PROPERTIES
        PASS_REGULAR_EXPRESSION "bounded client call expired" LABELS "framework;linux-host" TIMEOUT 90)
    foreach(_linux_host_test IN ITEMS linux-atspi-tree linux-sdl-window-x11
            linux-sdl-window-x11-control linux-plugin-view-host-x11
            linux-plugin-view-host-x11-accessibility linux-plugin-view-host-x11-unload)
        set_tests_properties(vellum.framework.${_linux_host_test} PROPERTIES
            SKIP_RETURN_CODE 77 LABELS "framework;linux-host" TIMEOUT 90)
    endforeach()
    # They share one X server, whose pointer, focus and top window belong to one
    # test at a time.
    foreach(_linux_display_test IN ITEMS linux-sdl-window-x11 linux-sdl-window-x11-control
            linux-plugin-view-host-x11 linux-plugin-view-host-x11-accessibility
            linux-plugin-view-host-x11-pixels linux-plugin-view-host-x11-unload)
        set_tests_properties(vellum.framework.${_linux_display_test} PROPERTIES
            RESOURCE_LOCK vellum-x11-display)
    endforeach()
    # They wait a moment for the server. One that never answers is a failure, not
    # a skip.
    foreach(_linux_display_test IN ITEMS linux-sdl-window-x11 linux-plugin-view-host-x11
            linux-plugin-view-host-x11-pixels)
        add_test(NAME vellum.framework.${_linux_display_test}-no-server-failure
            COMMAND "${CMAKE_COMMAND}"
                -DTEST_EXECUTABLE=$<TARGET_FILE:vellum-framework-${_linux_display_test}-test>
                -DTEST_ENVIRONMENT=DISPLAY=:32123
                "-DEXPECTED_OUTPUT=does not answer"
                -P "${PROJECT_SOURCE_DIR}/cmake/CheckRequiredGpuFailure.cmake")
        set_tests_properties(vellum.framework.${_linux_display_test}-no-server-failure
            PROPERTIES LABELS "framework;linux-host" TIMEOUT 90)
    endforeach()
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES ${_vellum_linux_host_sources})
endif()

# Linux host logic with no platform dependency: the AT-SPI role/state tables and
# the X11 resize-echo filter are constants and serial arithmetic, so they run
# everywhere and a regression shows on the first platform that builds.
vellum_add_framework_test(atspi-mapping
    SOURCES atspi_mapping_test.cpp
    UNITS Vellum::MirrorView_core)
vellum_add_framework_test(x11-display-scale
    SOURCES x11_display_scale_test.cpp
    UNITS Vellum::MirrorView_core)
vellum_add_framework_test(x11-resize-echo
    SOURCES x11_resize_echo_test.cpp
    UNITS Vellum::MirrorView_core)

# The cross-platform accessibility tree snapshot and the platform provider seam.
vellum_add_framework_test(accessibility-tree
    SOURCES accessibility_tree_test.cpp
    UNITS Vellum::MirrorView_core)
vellum_add_framework_test(accessibility-provider
    SOURCES accessibility_provider_test.cpp
    UNITS Vellum::MirrorView_core)
if(WIN32)
    target_link_libraries(vellum-framework-accessibility-provider-test PRIVATE ole32)
endif()

if(WIN32)
    vellum_add_framework_test(windows-accessibility
        SOURCES windows_accessibility_test.cpp
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-windows-accessibility-test PRIVATE ole32 oleaut32)
    vellum_add_framework_test(windows-editor-overlays
        SOURCES windows_editor_overlays_test.cpp
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-windows-editor-overlays-test PRIVATE ole32 windowscodecs)
    set_tests_properties(vellum.framework.windows-editor-overlays
        PROPERTIES RESOURCE_LOCK windows-desktop TIMEOUT 90)
    vellum_add_framework_test(windows-editor-pointer
        SOURCES windows_editor_pointer_test.cpp
        UNITS Vellum::MirrorView_core)
    # These share the desktop's cursor, focus and topmost windows.
    set_tests_properties(vellum.framework.windows-editor-pointer
        PROPERTIES RESOURCE_LOCK windows-desktop)
    vellum_add_framework_test(windows-editor-keyboard
        SOURCES windows_editor_keyboard_test.cpp
        UNITS Vellum::MirrorView_core
        ARGS --except composition_messages_show_and_commit_the_input_methods_strings)
    set_tests_properties(vellum.framework.windows-editor-keyboard
        PROPERTIES RESOURCE_LOCK windows-desktop)
    # On its own, since a Windows without an input method may skip it.
    add_test(NAME vellum.framework.windows-editor-composition-strings
        COMMAND vellum-framework-windows-editor-keyboard-test
            --cases composition_messages_show_and_commit_the_input_methods_strings)
    set_tests_properties(vellum.framework.windows-editor-composition-strings
        PROPERTIES LABELS framework RESOURCE_LOCK windows-desktop SKIP_RETURN_CODE 77)
    vellum_add_framework_test(windows-popup-window
        SOURCES windows_popup_window_test.cpp
        UNITS Vellum::MirrorFoundation)
    target_link_libraries(vellum-framework-windows-popup-window-test PRIVATE comctl32)
    set_tests_properties(vellum.framework.windows-popup-window
        PROPERTIES RESOURCE_LOCK windows-desktop TIMEOUT 60)
    vellum_add_framework_test(windows-editor-frames
        SOURCES windows_editor_frames_test.cpp
        UNITS Vellum::MirrorView_core)
    set_tests_properties(vellum.framework.windows-editor-frames
        PROPERTIES RESOURCE_LOCK windows-desktop)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        windows_accessibility_test.cpp windows_editor_pointer_test.cpp
        windows_editor_overlays_test.cpp
        windows_editor_keyboard_test.cpp windows_editor_frames_test.cpp windows_popup_window_test.cpp)
endif()

if(WIN32 OR CMAKE_SYSTEM_NAME STREQUAL "Linux")
    vellum_add_framework_test(sdl-window-lifetime
        SOURCES sdl_window_lifetime_test.cpp
        UNITS Vellum::MirrorView_core
        ARGS --except unavailable_video_driver_returns_no_host)
    add_test(NAME vellum.framework.sdl-window-lifetime-no-driver
        COMMAND vellum-framework-sdl-window-lifetime-test --cases unavailable_video_driver_returns_no_host)
    set_tests_properties(vellum.framework.sdl-window-lifetime-no-driver PROPERTIES
        ENVIRONMENT "SDL_VIDEO_DRIVER=no-such-driver" LABELS framework TIMEOUT 60)
    # Check the error as well as the null result. A failed video startup
    # cannot stand in for a window that opened but has no renderer.
    add_test(NAME vellum.framework.sdl-window-lifetime-no-renderer
        COMMAND "${CMAKE_COMMAND}"
            -DTEST_EXECUTABLE=$<TARGET_FILE:vellum-framework-sdl-window-lifetime-test>
            -DTEST_ARGUMENT=--no-renderer
            -DTEST_ENVIRONMENT=SDL_RENDER_DRIVER=no-such-renderer
            -DEXPECTED_EXIT=0 "-DEXPECTED_OUTPUT=SDL_CreateRenderer failed"
            -P "${PROJECT_SOURCE_DIR}/cmake/CheckExitAndOutput.cmake")
    set_tests_properties(vellum.framework.sdl-window-lifetime
        vellum.framework.sdl-window-lifetime-no-renderer PROPERTIES
        LABELS framework RESOURCE_LOCK windows-desktop TIMEOUT 90)
    if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
        set_tests_properties(vellum.framework.sdl-window-lifetime
            vellum.framework.sdl-window-lifetime-no-driver
            vellum.framework.sdl-window-lifetime-no-renderer PROPERTIES LABELS "framework;linux-host")
        set_tests_properties(vellum.framework.sdl-window-lifetime
            vellum.framework.sdl-window-lifetime-no-renderer PROPERTIES RESOURCE_LOCK vellum-x11-display)
    endif()
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        sdl_window_lifetime_test.cpp)
endif()

if(WIN32 OR CMAKE_SYSTEM_NAME STREQUAL "Linux")
    # The shared libraries do not export SDL, so this links its own copy.
    vellum_add_framework_test(sdl-quit-hint
        SOURCES sdl_quit_hint_test.cpp
        UNITS SDL3-static)
    target_include_directories(vellum-framework-sdl-quit-hint-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/view/src")
    set_tests_properties(vellum.framework.sdl-quit-hint
        PROPERTIES RESOURCE_LOCK windows-desktop TIMEOUT 60)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        sdl_quit_hint_test.cpp)
endif()

# The Windows editor's pointer, keyboard and surface-lifecycle logic carries no
# <windows.h>, so these run on every platform rather than only on Windows.
vellum_add_framework_test(win-plugin-input-router
    SOURCES win_plugin_input_router_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(host-window-input
    SOURCES host_window_input_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(editor-keyboard
    SOURCES editor_keyboard_test.cpp
    UNITS Vellum::MirrorView_core)
vellum_add_framework_test(win-pointer-input
    SOURCES win_pointer_input_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(scripted-ui-param-model
    SOURCES scripted_ui_param_model_test.cpp
    UNITS Vellum::MirrorView_script Vellum::Value)

vellum_add_framework_test(design-codegen-web-grid
    SOURCES design_codegen_web_grid_test.cpp
    UNITS Vellum::MirrorView_script)

vellum_add_framework_test(design-frame-host-param
    SOURCES design_frame_host_param_test.cpp
    UNITS Vellum::MirrorView_core Vellum::Value)

# The test image and unit libraries must observe the same process-wide state
# through the out-of-line accessors used when inline visibility is hidden.
vellum_add_framework_test(singleton-across-images
    SOURCES singleton_across_images_test.cpp
    UNITS Vellum::MirrorView_core Vellum::MirrorState_core Vellum::Value)

# The preset library is a Linux and Windows port: the macOS unit library is
# built from Pulp and does not carry it. Where the state unit is built from
# the framework sources, this test links the ported preset_library.cpp (with
# the metadata store, program map and preset manager it sits on), so the port
# must compile, link and behave.
if((CMAKE_SYSTEM_NAME STREQUAL "Linux" OR WIN32) AND TARGET Vellum::MirrorState_core)
    vellum_add_framework_test(preset-library
        SOURCES preset_library_test.cpp
        UNITS Vellum::MirrorState_core)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        preset_library_test.cpp)
endif()

vellum_add_framework_test(host-param-surface-model
    SOURCES host_param_surface_model_test.cpp
    UNITS Vellum::MirrorView_core Vellum::Value)

vellum_add_framework_test(js-bytecode-embed
    SOURCES js_bytecode_embed_test.cpp
    UNITS Vellum::MirrorView_script
           js_bytecode_embed_fixture js_bytecode_embed_bridge_fixture)
target_include_directories(vellum-framework-js-bytecode-embed-test PRIVATE
    "${CMAKE_BINARY_DIR}")
target_compile_definitions(vellum-framework-js-bytecode-embed-test PRIVATE
    VELLUM_TEST_JS_BYTECODE_FIXTURE="${PROJECT_SOURCE_DIR}/fixtures/js-bytecode/bytecode_fixture.js")

vellum_add_framework_test(painted-bounds
    SOURCES painted_bounds_test.cpp
    UNITS Vellum::MirrorView_core)

vellum_add_framework_test(text-button-alignment
    SOURCES text_button_alignment_test.cpp
    UNITS Vellum::MirrorView_core Vellum::MirrorCanvas)

vellum_add_framework_test(jsx-lock
    SOURCES jsx_lock_test.cpp
    UNITS Vellum::MirrorView_script)

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    # NSAccessibility roles, the element tree the editor view hands to AppKit and
    # the painted-text backend, queried in process on views that are never put
    # in a window.
    vellum_add_framework_test(macos-accessibility-roles
        SOURCES macos_accessibility_roles_test.mm
        UNITS Vellum::MirrorView_core)
    target_compile_options(vellum-framework-macos-accessibility-roles-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-framework-macos-accessibility-roles-test PRIVATE
        "-framework AppKit")
    vellum_add_framework_test(macos-text-accessibility
        SOURCES macos_text_accessibility_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-macos-text-accessibility-test PRIVATE
        "-framework AppKit")

    # The standalone window host's content view in the accessibility tree; the
    # window is created and never shown.
    vellum_add_framework_test(macos-window-host-accessibility
        SOURCES macos_window_host_accessibility_test.mm
        UNITS Vellum::MirrorView_core)
    target_compile_options(vellum-framework-macos-window-host-accessibility-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-framework-macos-window-host-accessibility-test PRIVATE
        "-framework AppKit")

    # The shared view accessibility methods are installed by the first view,
    # not at image load; its own process, so no view exists before the check.
    vellum_add_framework_test(macos-view-accessibility-install
        SOURCES macos_view_accessibility_install_test.mm
        UNITS Vellum::MirrorView_core)
    target_compile_options(vellum-framework-macos-view-accessibility-install-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-framework-macos-view-accessibility-install-test PRIVATE
        "-framework AppKit")

    vellum_add_framework_test(main-thread-timer
        SOURCES main_thread_timer_test.mm
        UNITS Vellum::MirrorFoundation)
    target_link_libraries(vellum-framework-main-thread-timer-test PRIVATE "-framework CoreFoundation")
    set_tests_properties(vellum.framework.main-thread-timer PROPERTIES TIMEOUT 20)

    vellum_add_framework_test(main-thread-shared-source
        SOURCES main_thread_shared_source_test.mm
        UNITS Vellum::MirrorFoundation)
    target_link_libraries(vellum-framework-main-thread-shared-source-test PRIVATE "-framework CoreFoundation")
    set_tests_properties(vellum.framework.main-thread-shared-source PROPERTIES TIMEOUT 60)

    vellum_add_framework_test(main-thread-period-grid
        SOURCES main_thread_period_grid_test.mm
        UNITS Vellum::MirrorFoundation)
    target_link_libraries(vellum-framework-main-thread-period-grid-test PRIVATE "-framework CoreFoundation")
    set_tests_properties(vellum.framework.main-thread-period-grid PROPERTIES TIMEOUT 60)

    vellum_add_framework_test(native-dialog-delivery
        SOURCES native_dialog_delivery_test.cpp
        UNITS Vellum::MirrorFoundation)
    target_link_libraries(vellum-framework-native-dialog-delivery-test PRIVATE "-framework CoreFoundation")
    set_tests_properties(vellum.framework.native-dialog-delivery PROPERTIES TIMEOUT 15)

    vellum_add_framework_test(child-process-input-session
        SOURCES child_process_input_session_test.cpp
        UNITS Vellum::MirrorFoundation)
    set_tests_properties(vellum.framework.child-process-input-session PROPERTIES TIMEOUT 120)

    # Compiles its own copy of the durable file replacement so it can read the
    # drive-cache flush counter the implementation keeps for tests.
    vellum_add_framework_test(durable-file-replacement
        SOURCES durable_file_replacement_test.cpp
        UNITS Vellum::MirrorFoundation)
    target_sources(vellum-framework-durable-file-replacement-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/runtime/src/durable_file_replacement.cpp")
    target_include_directories(vellum-framework-durable-file-replacement-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/runtime/src")

    # A live WKWebView driven by the main run loop, never placed in a window.
    vellum_add_framework_test(web-view
        SOURCES web_view_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-web-view-test PRIVATE
        "-framework AppKit" "-framework CoreFoundation")
    # Six live panels, each allowed 5 s to become ready and 15 s for its first
    # evaluation, take 120 s when every one fails; the slack lets those
    # failures report instead of the run timing out.
    set_tests_properties(vellum.framework.web-view PROPERTIES TIMEOUT 180)

    # The plug-in view host parents a native child; never placed in a window.
    vellum_add_framework_test(plugin-view-host-native-child
        SOURCES plugin_view_host_native_child_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-plugin-view-host-native-child-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-native-child PROPERTIES TIMEOUT 60)

    # The plug-in view host's cursor decision over a native child; the window
    # is never ordered in.
    vellum_add_framework_test(plugin-view-host-cursor
        SOURCES plugin_view_host_cursor_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-plugin-view-host-cursor-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-cursor PROPERTIES TIMEOUT 60)

    # Real line and pixel scroll events through the plug-in view host; the
    # window is never ordered in.
    vellum_add_framework_test(plugin-view-host-wheel
        SOURCES plugin_view_host_wheel_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-plugin-view-host-wheel-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-wheel PROPERTIES TIMEOUT 60)

    vellum_add_framework_test(plugin-view-host-prewarm
        SOURCES plugin_view_host_prewarm_test.mm
        UNITS Vellum::MirrorView_core Vellum::MirrorCanvas)
    target_link_libraries(vellum-framework-plugin-view-host-prewarm-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-prewarm PROPERTIES TIMEOUT 60)

    # The plug-in view host leaves the keyboard to the DAW unless a text field
    # needs it; the window is never ordered in.
    vellum_add_framework_test(plugin-view-host-key-ownership
        SOURCES plugin_view_host_key_ownership_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-plugin-view-host-key-ownership-test PRIVATE
        "-framework AppKit")
    # NSZombieEnabled turns a message to a freed view into an abort, which the
    # close-from-a-key-handler case relies on.
    set_tests_properties(vellum.framework.plugin-view-host-key-ownership PROPERTIES TIMEOUT 60
        ENVIRONMENT "NSZombieEnabled=YES")

    # Opening, clicking and closing an editor loads no text-input frameworks.
    # Its own executable, so it always starts in a fresh process: a case that
    # types into a field leaves them loaded for the rest of its process. The
    # window is ordered in off every screen.
    vellum_add_framework_test(plugin-view-host-text-input-frameworks
        SOURCES plugin_view_host_text_input_frameworks_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-plugin-view-host-text-input-frameworks-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-text-input-frameworks PROPERTIES
        TIMEOUT 60 LABELS "framework;gui")

    # The keyboard contract a plug-in editor keeps with its DAW, ported from the
    # cases Pulp's own plug-in host is held to; the window is never ordered in.
    vellum_add_framework_test(plugin-view-host-key-contract
        SOURCES plugin_view_host_key_contract_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-plugin-view-host-key-contract-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-key-contract PROPERTIES TIMEOUT 60)

    # Modifier-key changes through the plug-in
    # view host; the window is never ordered in.
    vellum_add_framework_test(plugin-view-host-modifier-keys
        SOURCES plugin_view_host_modifier_keys_test.mm
        UNITS Vellum::MirrorView_core)
    target_link_libraries(vellum-framework-plugin-view-host-modifier-keys-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-modifier-keys PROPERTIES TIMEOUT 60)

    # The CPU window host settles hover under a still pointer before it paints;
    # the window is never ordered in.
    vellum_add_framework_test(mac-window-host-stationary-hover
        SOURCES mac_window_host_stationary_hover_test.mm
        UNITS Vellum::MirrorView_core)
    target_compile_options(vellum-framework-mac-window-host-stationary-hover-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-framework-mac-window-host-stationary-hover-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.mac-window-host-stationary-hover PROPERTIES TIMEOUT 60)

    # The plug-in view host settles hover under a still pointer in its frame,
    # and survives a hover callback that destroys it; the window is never
    # ordered in.
    vellum_add_framework_test(plugin-view-host-stationary-hover
        SOURCES plugin_view_host_stationary_hover_test.mm
        UNITS Vellum::MirrorView_core)
    target_compile_options(vellum-framework-plugin-view-host-stationary-hover-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-framework-plugin-view-host-stationary-hover-test PRIVATE
        "-framework AppKit")
    set_tests_properties(vellum.framework.plugin-view-host-stationary-hover PROPERTIES TIMEOUT 60)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
        main_thread_timer_test.mm main_thread_shared_source_test.mm
        main_thread_period_grid_test.mm native_dialog_delivery_test.cpp
        durable_file_replacement_test.cpp child_process_input_session_test.cpp
        macos_view_accessibility_install_test.mm
        macos_accessibility_roles_test.mm macos_text_accessibility_test.mm
        macos_window_host_accessibility_test.mm
        web_view_test.mm plugin_view_host_cursor_test.mm plugin_view_host_wheel_test.mm
        plugin_view_host_native_child_test.mm
        plugin_view_host_prewarm_test.mm
        plugin_view_host_key_ownership_test.mm
        plugin_view_host_text_input_frameworks_test.mm
        plugin_view_host_key_contract_test.mm
        plugin_view_host_modifier_keys_test.mm
        mac_window_host_stationary_hover_test.mm
        plugin_view_host_stationary_hover_test.mm)
endif()

# iOS-only: compiled by tools/mirror/consumer/ios-auv3 and ios-installed against
# the iOS SDKs, never by this macOS tree. Naming them here keeps the guard below
# honest.
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    ios_au_editor_controller_test.mm ios_installed_app_test.mm)

if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    add_executable(vellum-framework-accessibility-geometry-test accessibility_geometry_test.mm)
    target_include_directories(vellum-framework-accessibility-geometry-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/view/include"
        "${PROJECT_SOURCE_DIR}/framework/core/view/platform/mac"
        "${PROJECT_SOURCE_DIR}/framework/core/canvas/include")
    target_link_libraries(vellum-framework-accessibility-geometry-test PRIVATE "-framework AppKit")
    set_target_properties(vellum-framework-accessibility-geometry-test PROPERTIES
        OBJCXX_STANDARD 20 OBJCXX_STANDARD_REQUIRED ON)
    add_test(NAME vellum.framework.accessibility-geometry
        COMMAND vellum-framework-accessibility-geometry-test)
    set_tests_properties(vellum.framework.accessibility-geometry PROPERTIES LABELS framework)
endif()
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES accessibility_geometry_test.mm)

# MainThreadScope and MainThreadTimer through a host's run loop, the path every
# non-Apple platform takes (main_thread_host.cpp). The mirror compiles that file
# for Linux, so the test runs there.
if(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND TARGET Vellum::MirrorFoundation)
    vellum_add_framework_test(host-run-loop
        SOURCES host_run_loop_test.cpp
        UNITS Vellum::MirrorFoundation)
    set_tests_properties(vellum.framework.host-run-loop PROPERTIES TIMEOUT 60)
else()
    set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES host_run_loop_test.cpp)
endif()

# The Windows Bonjour backend loads dnssd.dll at run time. The test source is
# named on every platform so the registration check below holds; it builds only
# where the mirror compiles the backend.
# The DNS-SD seam test drives the same backend through a fake dnssd.dll.
set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES
    windows_bonjour_backend_test.cpp windows_bonjour_dnssd_test.cpp)
if(WIN32 AND TARGET Vellum::MirrorFoundation)
    vellum_add_framework_test(windows-bonjour-backend
        SOURCES windows_bonjour_backend_test.cpp
        UNITS Vellum::MirrorFoundation)
    target_include_directories(vellum-framework-windows-bonjour-backend-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/events/platform/win")
    set_tests_properties(vellum.framework.windows-bonjour-backend PROPERTIES TIMEOUT 60)
    vellum_add_framework_test(windows-bonjour-dnssd
        SOURCES windows_bonjour_dnssd_test.cpp
        UNITS Vellum::MirrorFoundation)
    target_include_directories(vellum-framework-windows-bonjour-dnssd-test PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/events/platform/win")
    set_tests_properties(vellum.framework.windows-bonjour-dnssd PROPERTIES TIMEOUT 60)
endif()

# Every test file here must be registered above. A test file that no
# vellum_add_framework_test() names would build nothing and run nothing while
# the lane stays green, so configure refuses it.
file(GLOB _vellum_framework_test_files RELATIVE "${CMAKE_CURRENT_SOURCE_DIR}"
    CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/*_test.cpp" "${CMAKE_CURRENT_SOURCE_DIR}/*_test.mm")
get_property(_vellum_framework_registered GLOBAL PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES)
set(_vellum_framework_unregistered)
foreach(_file IN LISTS _vellum_framework_test_files)
    if(NOT _file IN_LIST _vellum_framework_registered)
        list(APPEND _vellum_framework_unregistered "${_file}")
    endif()
endforeach()
if(_vellum_framework_unregistered)
    message(FATAL_ERROR "tools/framework-tests: no vellum_add_framework_test() registers "
        "${_vellum_framework_unregistered}")
endif()
