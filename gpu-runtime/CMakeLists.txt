cmake_minimum_required(VERSION 3.24)

# The GPU device layer shared by GPU audio and rendering. It is its own project
# so it builds on its own (cmake -S gpu-runtime) and depends on neither Pulp nor
# Vellum: an audio-only GPU plug-in links it without a UI framework, and a
# renderer links it without an audio framework.
#
# Targets:
#   VellumGpuRuntime::DeviceApi  INTERFACE. The device headers under
#                                <gpu_runtime/...>: opaque handles only, so it
#                                names no Dawn, WebGPU or Skia dependency.
#   VellumGpuRuntime::Bootstrap  STATIC. The image's one Dawn proc-table
#                                coordinator (ABI v1 plus per-bundle
#                                registration). Names no Dawn type.
#   VellumGpuRuntime::Device     STATIC. The Dawn surface and compute
#                                implementation, the native bootstrap, GPU
#                                diagnostics and the host hooks. Needs the
#                                locked Dawn build (GPU_RUNTIME_SKIA_DIR or
#                                GPU_RUNTIME_RENDERER_ARCHIVE) and no Skia. Under
#                                Emscripten: compute only, on the emdawnwebgpu
#                                port cmake/GpuRuntimeDawnWeb.cmake pins.
#   VellumGpuRuntime::SkiaLogBridge
#                                STATIC. The one piece that names Skia: routes
#                                Skia's log handler into the diagnostic sink.
#                                A renderer that links Skia registers it.
#
# Device objects are compiled with hidden visibility, so a plug-in that links
# them statically exports none of them and each bundle keeps its own copy.
#
# renderer-lock.json is the one place the Skia/Dawn milestone and the
# skia-builder digests are written; cmake/GpuRuntimeRendererLock.cmake reads it
# for every build that needs the pin.
#
# The version is the Vellum release version: gpu-runtime is published from
# every Vellum tag with the same number.
if(NOT DEFINED Vellum_VERSION)
    file(STRINGS "${CMAKE_CURRENT_LIST_DIR}/../CMakeLists.txt" _gpu_runtime_version_line
        REGEX "^    VERSION [0-9]+\\.[0-9]+\\.[0-9]+$" LIMIT_COUNT 1)
    string(STRIP "${_gpu_runtime_version_line}" _gpu_runtime_version_line)
    string(REPLACE "VERSION " "" Vellum_VERSION "${_gpu_runtime_version_line}")
    if(NOT Vellum_VERSION MATCHES "^[0-9]+\\.[0-9]+\\.[0-9]+$")
        message(FATAL_ERROR
            "gpu-runtime: cannot read the Vellum version from ../CMakeLists.txt")
    endif()
endif()

project(VellumGpuRuntime
    VERSION ${Vellum_VERSION}
    DESCRIPTION "GPU device layer shared by GPU audio and rendering"
    LANGUAGES CXX)
if(APPLE)
    enable_language(OBJCXX)
endif()

if(PROJECT_IS_TOP_LEVEL)
    include(CTest)
    set(CMAKE_CXX_STANDARD 20)
    set(CMAKE_CXX_STANDARD_REQUIRED ON)
    set(CMAKE_CXX_EXTENSIONS OFF)
endif()
include(GNUInstallDirs)
include(CMakePackageConfigHelpers)
include("${CMAKE_CURRENT_LIST_DIR}/cmake/GpuRuntimeRendererLock.cmake")

option(GPU_RUNTIME_BUILD_TESTS "Build the gpu-runtime tests" ${BUILD_TESTING})
option(GPU_RUNTIME_BUILD_GRAPHITE_HOST_TESTS
    "Opt-in physical Intel Graphite pixel qualification in older-SDK hosts" OFF)
if(GPU_RUNTIME_BUILD_GRAPHITE_HOST_TESTS AND NOT GPU_RUNTIME_BUILD_TESTS)
    message(FATAL_ERROR "Graphite host qualification requires GPU_RUNTIME_BUILD_TESTS=ON")
endif()
option(GPU_RUNTIME_INSTALL "Install the VellumGpuRuntime CMake package" ${PROJECT_IS_TOP_LEVEL})
option(GPU_RUNTIME_BENCHMARK
    "Expose the benchmark perf-counter hooks in the device API" OFF)

add_library(gpu-runtime-device-api INTERFACE)
add_library(VellumGpuRuntime::DeviceApi ALIAS gpu-runtime-device-api)
set_target_properties(gpu-runtime-device-api PROPERTIES EXPORT_NAME DeviceApi)
target_include_directories(gpu-runtime-device-api INTERFACE
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>)
target_compile_features(gpu-runtime-device-api INTERFACE cxx_std_20)
# The benchmark hooks change the GpuCompute vtable, so the definition travels
# with the target: every consumer and the implementation agree on it.
if(GPU_RUNTIME_BENCHMARK)
    target_compile_definitions(gpu-runtime-device-api INTERFACE GPU_RUNTIME_BENCHMARK=1)
endif()

set(GPU_RUNTIME_SKIA_DIR "" CACHE PATH
    "An extracted locked skia-builder asset, for the device library's Dawn")
set(GPU_RUNTIME_RENDERER_ARCHIVE "" CACHE FILEPATH
    "The locked skia-builder asset itself, for the device library's Dawn")
option(GPU_RUNTIME_REQUIRE_DEVICE "Fail configure unless the device library can be built" OFF)
option(GPU_RUNTIME_INSTALL_DAWN
    "Install the locked libdawn_combined.a beside the device library" ON)
option(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS
    "Give the device library no native proc-table default; the host must bootstrap" OFF)

add_library(gpu-runtime-bootstrap STATIC src/dawn_bootstrap.cpp)
add_library(VellumGpuRuntime::Bootstrap ALIAS gpu-runtime-bootstrap)
set_target_properties(gpu-runtime-bootstrap PROPERTIES
    EXPORT_NAME Bootstrap
    OUTPUT_NAME gpu-runtime-bootstrap
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN ON
    POSITION_INDEPENDENT_CODE ON)
target_compile_definitions(gpu-runtime-bootstrap PRIVATE
    GPU_RUNTIME_VERSION="${PROJECT_VERSION}")
target_link_libraries(gpu-runtime-bootstrap PUBLIC VellumGpuRuntime::DeviceApi)

include("${CMAKE_CURRENT_LIST_DIR}/../cmake/VellumSkiaDawnPlatform.cmake")
vellum_skia_dawn_platform_key("${CMAKE_SYSTEM_NAME}" "${CMAKE_SYSTEM_PROCESSOR}"
    "${ANDROID_ABI}" _gpu_runtime_platform QUIET)
gpu_runtime_renderer_lock_has_platform("${_gpu_runtime_platform}" _gpu_runtime_platform_locked)
if(NOT _gpu_runtime_platform_locked)
    set(_gpu_runtime_platform "")
endif()
set(GPU_RUNTIME_HAS_DEVICE OFF)
# The installed package config checks the shipped Dawn library against this
# platform's row of the lock, under this file name.
set(GPU_RUNTIME_PLATFORM "${_gpu_runtime_platform}")
if(_gpu_runtime_platform MATCHES "^windows-")
    set(GPU_RUNTIME_DAWN_FILE "dawn_combined.lib")
else()
    set(GPU_RUNTIME_DAWN_FILE "libdawn_combined.a")
endif()
if(CMAKE_SYSTEM_NAME STREQUAL "Windows")
    add_library(gpu-runtime-windows-std-exceptions OBJECT src/windows_std_exceptions.cpp)
    target_compile_features(gpu-runtime-windows-std-exceptions PRIVATE cxx_std_20)
    target_compile_options(gpu-runtime-windows-std-exceptions PRIVATE /EHsc /Ob0)
endif()
if(EMSCRIPTEN)
    # The browser build: Dawn is Emscripten's pinned port, never the wasm32 Skia
    # archive. A project that adds this one asks for it with
    # GPU_RUNTIME_REQUIRE_DEVICE; a page that only draws needs no device library.
    if(PROJECT_IS_TOP_LEVEL OR GPU_RUNTIME_REQUIRE_DEVICE)
        include("${CMAKE_CURRENT_LIST_DIR}/cmake/GpuRuntimeDawnWeb.cmake")
        gpu_runtime_find_web_dawn()
        set(GPU_RUNTIME_HAS_DEVICE ON)
    endif()
elseif(_gpu_runtime_platform)
    include("${CMAKE_CURRENT_LIST_DIR}/cmake/GpuRuntimeDawn.cmake")
    set(_gpu_runtime_dawn_args PLATFORM ${_gpu_runtime_platform}
        SKIA_DIR "${GPU_RUNTIME_SKIA_DIR}" ARCHIVE "${GPU_RUNTIME_RENDERER_ARCHIVE}")
    if(GPU_RUNTIME_REQUIRE_DEVICE)
        list(APPEND _gpu_runtime_dawn_args REQUIRED)
    endif()
    gpu_runtime_find_dawn(${_gpu_runtime_dawn_args})
    set(GPU_RUNTIME_HAS_DEVICE ${GPU_RUNTIME_HAS_DAWN})
elseif(GPU_RUNTIME_REQUIRE_DEVICE)
    message(FATAL_ERROR "gpu-runtime: the locked device library is unavailable for "
        "${CMAKE_SYSTEM_NAME}/${CMAKE_SYSTEM_PROCESSOR}/${ANDROID_ABI}")
endif()

if(GPU_RUNTIME_HAS_DEVICE)
    set(_gpu_runtime_device_sources
        src/dawn_blob_cache.cpp
        src/dawn_native_bootstrap.cpp
        src/device_release.cpp
        src/gpu_compute.cpp
        src/gpu_diagnostics.cpp
        src/gpu_proc_installer.cpp
        src/gpu_startup_report.cpp
        src/gpu_surface_dawn.cpp
        src/host_hooks.cpp
        src/render_observer.cpp)
    if(EMSCRIPTEN)
        # Compute only: the page owns the surface, the proc table is native Dawn's,
        # and the device comes from JavaScript.
        set(_gpu_runtime_device_sources
            src/gpu_compute.cpp src/gpu_diagnostics.cpp src/host_hooks.cpp)
    endif()
    add_library(gpu-runtime-device STATIC ${_gpu_runtime_device_sources})
    if(APPLE AND NOT IOS)
        target_sources(gpu-runtime-device PRIVATE src/metal_surface_mac.mm)
    elseif(IOS)
        target_sources(gpu-runtime-device PRIVATE src/metal_surface_ios.mm)
    endif()
    add_library(VellumGpuRuntime::Device ALIAS gpu-runtime-device)
    set_target_properties(gpu-runtime-device PROPERTIES
        EXPORT_NAME Device
        OUTPUT_NAME gpu-runtime-device
        CXX_VISIBILITY_PRESET hidden
        OBJCXX_VISIBILITY_PRESET hidden
        VISIBILITY_INLINES_HIDDEN ON
        POSITION_INDEPENDENT_CODE ON)
    target_include_directories(gpu-runtime-device PRIVATE src)
    target_compile_definitions(gpu-runtime-device PRIVATE
        GPU_RUNTIME_HAS_DAWN=1
        GPU_RUNTIME_SKIA_MILESTONE=${GPU_RUNTIME_SKIA_MILESTONE})
    if(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
        target_compile_definitions(gpu-runtime-device PRIVATE GPU_RUNTIME_HOST_OWNS_DAWN_PROCS=1)
    endif()
    target_link_libraries(gpu-runtime-device
        PUBLIC VellumGpuRuntime::DeviceApi VellumGpuRuntime::Bootstrap
        PRIVATE $<BUILD_INTERFACE:VellumGpuRuntime::Dawn>)
    # A static library carries its link dependencies to the consumer; the
    # installed package re-creates VellumGpuRuntime::Dawn from the locked
    # asset (VellumGpuRuntimeConfig.cmake).
    target_link_libraries(gpu-runtime-device INTERFACE $<INSTALL_INTERFACE:VellumGpuRuntime::Dawn>)
    if(APPLE)
        if(IOS)
            set(_gpu_runtime_apple_ui "-framework UIKit")
        else()
            set(_gpu_runtime_apple_ui "-framework Cocoa")
        endif()
        target_link_libraries(gpu-runtime-device PRIVATE
            "${_gpu_runtime_apple_ui}" "-framework Metal" "-framework QuartzCore")
    elseif(ANDROID)
        target_link_libraries(gpu-runtime-device PRIVATE android log)
    endif()

    # The installed provider is the one image that intentionally exposes the
    # gpu_runtime surface ABI. Keep the standalone static archive hidden so
    # plug-ins retain their private runtime copy. The pinned headers carry no
    # export attributes, so this variant compiles with default visibility and
    # the provider's Mach-O export allowlist (cmake/skia_dawn_provider.exports)
    # is what limits the image to the gpu_runtime and Vellum namespaces.
    if(GPU_RUNTIME_BUILD_PROVIDER)
        add_library(gpu-runtime-device-provider STATIC ${_gpu_runtime_device_sources})
        add_library(VellumGpuRuntime::DeviceProvider ALIAS gpu-runtime-device-provider)
        set_target_properties(gpu-runtime-device-provider PROPERTIES
            OUTPUT_NAME gpu-runtime-device-provider
            CXX_VISIBILITY_PRESET default
            OBJCXX_VISIBILITY_PRESET default
            VISIBILITY_INLINES_HIDDEN OFF
            POSITION_INDEPENDENT_CODE ON)
        if(APPLE AND NOT IOS)
            target_sources(gpu-runtime-device-provider PRIVATE src/metal_surface_mac.mm)
        elseif(IOS)
            target_sources(gpu-runtime-device-provider PRIVATE src/metal_surface_ios.mm)
        endif()
        target_include_directories(gpu-runtime-device-provider PRIVATE src)
        target_compile_definitions(gpu-runtime-device-provider PRIVATE
            GPU_RUNTIME_HAS_DAWN=1
            GPU_RUNTIME_SKIA_MILESTONE=${GPU_RUNTIME_SKIA_MILESTONE})
        if(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
            target_compile_definitions(gpu-runtime-device-provider PRIVATE
                GPU_RUNTIME_HOST_OWNS_DAWN_PROCS=1)
        endif()
        target_link_libraries(gpu-runtime-device-provider
            PUBLIC VellumGpuRuntime::DeviceApi VellumGpuRuntime::Bootstrap
            PRIVATE VellumGpuRuntime::Dawn)
        if(APPLE)
            target_link_libraries(gpu-runtime-device-provider PRIVATE
                "${_gpu_runtime_apple_ui}" "-framework Metal" "-framework QuartzCore")
        elseif(ANDROID)
            target_link_libraries(gpu-runtime-device-provider PRIVATE android log)
        endif()
    endif()

endif()

if(GPU_RUNTIME_HAS_DEVICE AND NOT EMSCRIPTEN)
    add_library(gpu-runtime-skia-log-bridge STATIC src/skia_log_bridge.cpp)
    add_library(VellumGpuRuntime::SkiaLogBridge ALIAS gpu-runtime-skia-log-bridge)
    set_target_properties(gpu-runtime-skia-log-bridge PROPERTIES
        EXPORT_NAME SkiaLogBridge
        OUTPUT_NAME gpu-runtime-skia-log-bridge
        CXX_VISIBILITY_PRESET hidden
        VISIBILITY_INLINES_HIDDEN ON
        POSITION_INDEPENDENT_CODE ON)
    # Skia's headers only; the image that registers the bridge links Skia.
    target_include_directories(gpu-runtime-skia-log-bridge PRIVATE
        "${CMAKE_CURRENT_LIST_DIR}/include"
        "${GPU_RUNTIME_DAWN_DIR}/build/include")
    target_compile_definitions(gpu-runtime-skia-log-bridge PRIVATE SK_RELEASE)
    # Keep the installed package contract: consumers that link only the
    # bridge receive the Device implementation and its public API headers.
    # In-tree mirror consumers use DeviceApi while the mirror closure filters
    # the hidden Device archive from the exported provider.
    target_link_libraries(gpu-runtime-skia-log-bridge INTERFACE
        $<BUILD_INTERFACE:VellumGpuRuntime::DeviceApi>
        $<INSTALL_INTERFACE:VellumGpuRuntime::Device>)
endif()

if(GPU_RUNTIME_BUILD_TESTS)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    add_executable(gpu-runtime-bootstrap-test tests/bootstrap_test.cpp)
    target_link_libraries(gpu-runtime-bootstrap-test PRIVATE VellumGpuRuntime::Bootstrap)
    target_include_directories(gpu-runtime-bootstrap-test PRIVATE src)
    target_compile_definitions(gpu-runtime-bootstrap-test PRIVATE
        GPU_RUNTIME_EXPECTED_VERSION="${PROJECT_VERSION}")
    # Its registrations throw, which Emscripten's default build turns into an abort.
    # A page has no proc table to coordinate.
    if(NOT EMSCRIPTEN)
        add_test(NAME gpu-runtime.bootstrap COMMAND gpu-runtime-bootstrap-test)
    endif()
    if(GPU_RUNTIME_HAS_DEVICE AND NOT EMSCRIPTEN)
        add_executable(gpu-runtime-device-test tests/device_test.cpp)
        target_link_libraries(gpu-runtime-device-test PRIVATE VellumGpuRuntime::Device VellumGpuRuntime::Dawn)
        target_include_directories(gpu-runtime-device-test PRIVATE src)
        if(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
            target_compile_definitions(gpu-runtime-device-test PRIVATE
                GPU_RUNTIME_HOST_OWNS_DAWN_PROCS=1)
        endif()
        add_test(NAME gpu-runtime.device COMMAND gpu-runtime-device-test)
        add_executable(gpu-runtime-blob-cache-test tests/dawn_blob_cache_test.cpp)
        target_link_libraries(gpu-runtime-blob-cache-test PRIVATE VellumGpuRuntime::Device VellumGpuRuntime::Dawn)
        target_include_directories(gpu-runtime-blob-cache-test PRIVATE src)
        if(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
            target_compile_definitions(gpu-runtime-blob-cache-test PRIVATE
                GPU_RUNTIME_HOST_OWNS_DAWN_PROCS=1)
        endif()
        add_test(NAME gpu-runtime.blob-cache COMMAND gpu-runtime-blob-cache-test)
        # 77 means the device part found no adapter: Skipped, never Passed.
        set_tests_properties(gpu-runtime.blob-cache PROPERTIES SKIP_RETURN_CODE 77)
        # Each control runs the same executable through expect_exit.cmake, which
        # pins the GPU policy it tests (the caller's VELLUM_REQUIRE_GPU and
        # GPU_RUNTIME_REQUIRE_ADAPTER are cleared) and requires the exact exit
        # code and diagnostics. A regex alone ignores the exit code, and
        # SKIP_RETURN_CODE or WILL_FAIL would accept other outcomes.
        set(_blob_cache_policy_env VELLUM_REQUIRE_GPU GPU_RUNTIME_REQUIRE_ADAPTER)
        # No adapter, none required: the child must exit 77 (skipped), not 0.
        add_test(NAME gpu-runtime.blob-cache-no-adapter
            COMMAND "${CMAKE_COMMAND}"
                "-DCOMMAND=$<TARGET_FILE:gpu-runtime-blob-cache-test>"
                -DEXPECT_EXIT=77
                "-DEXPECT_OUTPUT=skipped the device part"
                "-DSET_ENV=VELLUM_TEST_NO_GPU_ADAPTER=1"
                "-DUNSET_ENV=${_blob_cache_policy_env}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/expect_exit.cmake")
        # No adapter, one required: exactly one failure (the required adapter),
        # exit 1. A skip, a success, a crash or a second failure all fail this.
        add_test(NAME gpu-runtime.blob-cache-adapter-required
            COMMAND "${CMAKE_COMMAND}"
                "-DCOMMAND=$<TARGET_FILE:gpu-runtime-blob-cache-test>"
                -DEXPECT_EXIT=1
                "-DEXPECT_OUTPUT=FAIL: no GPU adapter, and an adapter is required;dawn_blob_cache_test: 1 failure\\(s\\)"
                "-DSET_ENV=VELLUM_TEST_NO_GPU_ADAPTER=1;VELLUM_REQUIRE_GPU=1"
                "-DUNSET_ENV=GPU_RUNTIME_REQUIRE_ADAPTER"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/expect_exit.cmake")
        # An adapter is present but setup fails: a failure, never a skip, even
        # when no adapter is required.
        add_test(NAME gpu-runtime.blob-cache-setup-failure
            COMMAND "${CMAKE_COMMAND}"
                "-DCOMMAND=$<TARGET_FILE:gpu-runtime-blob-cache-test>"
                -DEXPECT_EXIT=1
                "-DEXPECT_OUTPUT=FAIL: GPU setup failed with an adapter present;dawn_blob_cache_test: 1 failure\\(s\\)"
                "-DSET_ENV=VELLUM_TEST_GPU_SETUP_FAILURE=1"
                "-DUNSET_ENV=${_blob_cache_policy_env}"
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/expect_exit.cmake")
        add_executable(gpu-runtime-device-release-test tests/device_release_test.cpp)
        target_link_libraries(gpu-runtime-device-release-test PRIVATE
            VellumGpuRuntime::Device VellumGpuRuntime::Dawn)
        target_include_directories(gpu-runtime-device-release-test PRIVATE src)
        if(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
            target_compile_definitions(gpu-runtime-device-release-test PRIVATE
                GPU_RUNTIME_HOST_OWNS_DAWN_PROCS=1)
        endif()
        # The surface cases skip (77) without a GPU, and fail instead where the
        # build requires one.
        add_test(NAME gpu-runtime.device-release COMMAND gpu-runtime-device-release-test)
        set_tests_properties(gpu-runtime.device-release PROPERTIES TIMEOUT 120 SKIP_RETURN_CODE 77)
        if(VELLUM_REQUIRE_GPU)
            target_compile_definitions(gpu-runtime-device-release-test PRIVATE
                GPU_RUNTIME_REQUIRE_GPU_DEVICE=1)
        endif()
        # The queue cases need no GPU. They compile the queue with its test
        # hooks, which the runtime itself is built without.
        add_executable(gpu-runtime-device-release-queue-test
            tests/device_release_queue_test.cpp src/device_release.cpp)
        target_include_directories(gpu-runtime-device-release-queue-test PRIVATE src)
        target_compile_features(gpu-runtime-device-release-queue-test PRIVATE cxx_std_20)
        target_compile_definitions(gpu-runtime-device-release-queue-test PRIVATE
            GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS=1)
        add_test(NAME gpu-runtime.device-release-queue
            COMMAND gpu-runtime-device-release-queue-test queue)
        set_tests_properties(gpu-runtime.device-release-queue PROPERTIES TIMEOUT 60)
        add_test(NAME gpu-runtime.device-release-shutdown-overlap
            COMMAND gpu-runtime-device-release-queue-test overlap)
        set_tests_properties(gpu-runtime.device-release-shutdown-overlap PROPERTIES
            PASS_REGULAR_EXPRESSION "PASS handoff racing shutdown"
            FAIL_REGULAR_EXPRESSION "FAIL" TIMEOUT 60)
        if(APPLE)
            # A plug-in links gpu-runtime statically and can be unloaded right
            # after its editor closes: the module carries its own copy of the
            # device-release queue, as a plug-in does, and the host unloads it
            # with a release still queued.
            add_library(gpu-runtime-device-release-module MODULE
                tests/device_release_module.cpp src/device_release.cpp)
            target_include_directories(gpu-runtime-device-release-module PRIVATE src)
            target_compile_features(gpu-runtime-device-release-module PRIVATE cxx_std_20)
            target_compile_definitions(gpu-runtime-device-release-module PRIVATE
                GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS=1)
            add_executable(gpu-runtime-device-release-unload-test
                tests/device_release_unload_test.cpp src/device_release.cpp)
            target_include_directories(gpu-runtime-device-release-unload-test PRIVATE src)
            target_compile_features(gpu-runtime-device-release-unload-test PRIVATE cxx_std_20)
            target_compile_definitions(gpu-runtime-device-release-unload-test PRIVATE
                GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS=1)
            add_test(NAME gpu-runtime.device-release-unload
                COMMAND gpu-runtime-device-release-unload-test unload
                    $<TARGET_FILE:gpu-runtime-device-release-module>)
            set_tests_properties(gpu-runtime.device-release-unload PROPERTIES
                PASS_REGULAR_EXPRESSION "PASS release and its captures finished before dlclose returned"
                FAIL_REGULAR_EXPRESSION "FAIL" TIMEOUT 60)
            # Control: without the drain, dlclose returns with the release
            # still outstanding, which the test above would report.
            add_test(NAME gpu-runtime.device-release-unload-no-drain
                COMMAND gpu-runtime-device-release-unload-test unload-no-drain
                    $<TARGET_FILE:gpu-runtime-device-release-module>)
            set_tests_properties(gpu-runtime.device-release-unload-no-drain PROPERTIES
                PASS_REGULAR_EXPRESSION "CONTROL dlclose returned with the release outstanding"
                FAIL_REGULAR_EXPRESSION "FAIL" TIMEOUT 60)
            add_test(NAME gpu-runtime.device-release-exit
                COMMAND gpu-runtime-device-release-unload-test exit)
            set_tests_properties(gpu-runtime.device-release-exit PROPERTIES
                PASS_REGULAR_EXPRESSION "released before exit[\r\n]+captures destroyed before exit"
                TIMEOUT 60)
            # Control: without the drain the process exits before the release.
            add_test(NAME gpu-runtime.device-release-exit-no-drain
                COMMAND gpu-runtime-device-release-unload-test exit-no-drain)
            set_tests_properties(gpu-runtime.device-release-exit-no-drain PROPERTIES
                PASS_REGULAR_EXPRESSION "returning with the release queued"
                FAIL_REGULAR_EXPRESSION "released before exit|captures destroyed" TIMEOUT 60)
        endif()
    endif()
    if(GPU_RUNTIME_BUILD_GRAPHITE_HOST_TESTS)
        if(NOT APPLE OR NOT GPU_RUNTIME_HAS_DEVICE)
            message(FATAL_ERROR "Graphite host qualification requires the macOS device library")
        endif()
        # The device runtime itself does not link Skia. This opt-in renderer
        # consumer uses the Skia archive beside the already-verified Dawn.
        get_target_property(_gpu_runtime_dawn_library VellumGpuRuntime::Dawn IMPORTED_LOCATION)
        get_filename_component(_gpu_runtime_renderer_libdir "${_gpu_runtime_dawn_library}" DIRECTORY)
        if(NOT EXISTS "${_gpu_runtime_renderer_libdir}/libskia.a")
            message(FATAL_ERROR "Graphite host qualification needs the full renderer provider")
        endif()
        include("${CMAKE_CURRENT_LIST_DIR}/cmake/GpuRuntimeGraphiteHost.cmake")
        gpu_runtime_graphite_lock_platform("${CMAKE_SYSTEM_NAME}" "${CMAKE_SYSTEM_PROCESSOR}"
            "${ANDROID_ABI}" _gpu_runtime_graphite_platform)
        gpu_runtime_read_renderer_lock(PLATFORM ${_gpu_runtime_graphite_platform}
            PREFIX _gpu_runtime_graphite)
        file(SHA256 "${_gpu_runtime_renderer_libdir}/libskia.a" _gpu_runtime_graphite_actual)
        if(NOT _gpu_runtime_graphite_actual STREQUAL _gpu_runtime_graphite_SHA256_libskia.a)
            message(FATAL_ERROR "Graphite host qualification Skia library differs from renderer lock")
        endif()
        # Recheck identities before relinking if a provider is replaced in place.
        set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
            "${_gpu_runtime_dawn_library}" "${_gpu_runtime_renderer_libdir}/libskia.a")
        add_executable(gpu-runtime-graphite-host-probe tests/graphite_host_smoke.cpp)
        target_compile_definitions(gpu-runtime-graphite-host-probe PRIVATE SK_GRAPHITE SK_DAWN)
        target_link_libraries(gpu-runtime-graphite-host-probe PRIVATE
            VellumGpuRuntime::Device "${_gpu_runtime_renderer_libdir}/libskia.a"
            VellumGpuRuntime::Dawn "-framework CoreText" "-framework CoreGraphics")
        add_test(NAME gpu-runtime.graphite-old-sdk-host
            COMMAND "${Python3_EXECUTABLE}" -I
                "${CMAKE_CURRENT_SOURCE_DIR}/tools/check_graphite_host.py"
                --probe "$<TARGET_FILE:gpu-runtime-graphite-host-probe>"
                --output "${CMAKE_CURRENT_BINARY_DIR}/graphite-host-proof")
        set_tests_properties(gpu-runtime.graphite-old-sdk-host PROPERTIES
            LABELS "hardware;intel;graphite" TIMEOUT 120)
    endif()
    add_executable(gpu-runtime-device-api-consumer tests/device_api_consumer.cpp)
    target_link_libraries(gpu-runtime-device-api-consumer
        PRIVATE VellumGpuRuntime::DeviceApi)
    add_test(NAME gpu-runtime.device-api-consumer
        COMMAND gpu-runtime-device-api-consumer)
    add_test(NAME gpu-runtime.device-api-closure
        COMMAND "${Python3_EXECUTABLE}" -I
            "${CMAKE_CURRENT_SOURCE_DIR}/tools/check_device_api_closure.py"
            "${CMAKE_CURRENT_SOURCE_DIR}/include")
    add_test(NAME gpu-runtime.device-api-closure-unit
        COMMAND "${Python3_EXECUTABLE}" -I
            "${CMAKE_CURRENT_SOURCE_DIR}/tools/test_check_device_api_closure.py")
    add_test(NAME gpu-runtime.graphite-host-platform
        COMMAND "${CMAKE_COMMAND}"
            -DMODULE=${CMAKE_CURRENT_SOURCE_DIR}/cmake/GpuRuntimeGraphiteHost.cmake
            -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/graphite_host_platform_test.cmake")
    add_test(NAME gpu-runtime.graphite-host-checker-unit
        COMMAND "${Python3_EXECUTABLE}" -I
            "${CMAKE_CURRENT_SOURCE_DIR}/tools/test_check_graphite_host.py")
    add_test(NAME gpu-runtime.renderer-lock-reader
        COMMAND "${CMAKE_COMMAND}"
            -DLOCK_MODULE=${CMAKE_CURRENT_SOURCE_DIR}/cmake/GpuRuntimeRendererLock.cmake
            -DLOCK=${CMAKE_CURRENT_SOURCE_DIR}/renderer-lock.json
            -DWORK_DIR=${CMAKE_CURRENT_BINARY_DIR}/renderer-lock-reader
            -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/renderer_lock_reader_test.cmake")
    add_test(NAME gpu-runtime.web-dawn-pin
        COMMAND "${CMAKE_COMMAND}"
            -DPIN_MODULE=${CMAKE_CURRENT_SOURCE_DIR}/cmake/GpuRuntimeDawnWeb.cmake
            -DWORK_DIR=${CMAKE_CURRENT_BINARY_DIR}/web-dawn-pin
            -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/web_dawn_pin_test.cmake")
    if(EMSCRIPTEN AND GPU_RUNTIME_INSTALL AND GPU_RUNTIME_HAS_DEVICE)
        # Installs this build, links a page against the package and runs it.
        add_test(NAME gpu-runtime.web-consumer
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/tests/web_consumer_test.py"
                --build "${CMAKE_CURRENT_BINARY_DIR}" --cmake "${CMAKE_COMMAND}"
                --toolchain "${CMAKE_TOOLCHAIN_FILE}" --generator "${CMAKE_GENERATOR}"
                --version "${PROJECT_VERSION}")
        set_tests_properties(gpu-runtime.web-consumer PROPERTIES TIMEOUT 600 SKIP_RETURN_CODE 77)
    elseif(GPU_RUNTIME_INSTALL)
        add_test(NAME gpu-runtime.install-consumer
            COMMAND "${CMAKE_COMMAND}"
                -DBUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}
                -DSOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}
                -DWORK_DIR=${CMAKE_CURRENT_BINARY_DIR}/install-consumer
                -DVERSION=${PROJECT_VERSION}
                -DGENERATOR=${CMAKE_GENERATOR}
                -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/install_consumer_test.cmake")
        if(CMAKE_SYSTEM_NAME STREQUAL "Windows" AND GPU_RUNTIME_HAS_DEVICE)
            add_test(NAME gpu-runtime.windows-std-exceptions
                COMMAND "${CMAKE_COMMAND}"
                    -DBUILD_DIR=${CMAKE_CURRENT_BINARY_DIR}
                    -DSOURCE_DIR=${CMAKE_CURRENT_SOURCE_DIR}
                    -DWORK_DIR=${CMAKE_CURRENT_BINARY_DIR}/windows-std-exceptions
                    -DVERSION=${PROJECT_VERSION}
                    -DPLATFORM=${CMAKE_VS_PLATFORM_NAME}
                    -DCONFIG=$<CONFIG>
                    -P "${CMAKE_CURRENT_SOURCE_DIR}/tests/windows_std_exceptions_test.cmake")
        endif()
    endif()
endif()

if(GPU_RUNTIME_INSTALL)
    set(_gpu_runtime_install_targets gpu-runtime-device-api gpu-runtime-bootstrap)
    if(GPU_RUNTIME_HAS_DEVICE)
        list(APPEND _gpu_runtime_install_targets gpu-runtime-device)
        if(NOT EMSCRIPTEN)
            list(APPEND _gpu_runtime_install_targets gpu-runtime-skia-log-bridge)
        endif()
    endif()
    install(TARGETS ${_gpu_runtime_install_targets} EXPORT VellumGpuRuntimeTargets
        ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}")
    install(DIRECTORY include/gpu_runtime
        DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}")
    set(_gpu_runtime_cmake_dir "${CMAKE_INSTALL_LIBDIR}/cmake/VellumGpuRuntime")
    install(EXPORT VellumGpuRuntimeTargets
        NAMESPACE VellumGpuRuntime::
        DESTINATION "${_gpu_runtime_cmake_dir}")
    # The lock and its reader ship with the package, so a consumer reads the
    # same pin the runtime was built against.
    # A published package carries the locked Dawn build it was compiled
    # against, so an audio-only plug-in needs nothing else; the package config
    # checks its digest against the shipped lock before linking it.
    if(GPU_RUNTIME_HAS_DEVICE AND GPU_RUNTIME_INSTALL_DAWN AND NOT EMSCRIPTEN)
        if(NOT GPU_RUNTIME_DAWN_LIBRARY)
            message(FATAL_ERROR "gpu-runtime: no checked Dawn library to install")
        endif()
        install(FILES "${GPU_RUNTIME_DAWN_LIBRARY}" DESTINATION "${CMAKE_INSTALL_LIBDIR}")
    endif()
    # Beside GpuRuntimeDawn.cmake, which attaches it to VellumGpuRuntime::Dawn.
    if(TARGET gpu-runtime-windows-std-exceptions)
        install(FILES "$<TARGET_OBJECTS:gpu-runtime-windows-std-exceptions>"
            DESTINATION "${_gpu_runtime_cmake_dir}" RENAME windows_std_exceptions.obj)
    endif()
    install(FILES renderer-lock.json cmake/GpuRuntimeRendererLock.cmake
            cmake/GpuRuntimeDawn.cmake
        DESTINATION "${_gpu_runtime_cmake_dir}")
    set(_gpu_runtime_config cmake/VellumGpuRuntimeConfig.cmake.in)
    if(EMSCRIPTEN AND GPU_RUNTIME_HAS_DEVICE)
        set(_gpu_runtime_config cmake/VellumGpuRuntimeWebConfig.cmake.in)
        install(FILES cmake/GpuRuntimeDawnWeb.cmake DESTINATION "${_gpu_runtime_cmake_dir}")
    endif()
    configure_package_config_file(
        ${_gpu_runtime_config}
        "${CMAKE_CURRENT_BINARY_DIR}/VellumGpuRuntimeConfig.cmake"
        INSTALL_DESTINATION "${_gpu_runtime_cmake_dir}")
    write_basic_package_version_file(
        "${CMAKE_CURRENT_BINARY_DIR}/VellumGpuRuntimeConfigVersion.cmake"
        COMPATIBILITY ExactVersion)
    install(FILES
        "${CMAKE_CURRENT_BINARY_DIR}/VellumGpuRuntimeConfig.cmake"
        "${CMAKE_CURRENT_BINARY_DIR}/VellumGpuRuntimeConfigVersion.cmake"
        DESTINATION "${_gpu_runtime_cmake_dir}")
endif()
