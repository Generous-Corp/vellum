add_library(vellum-graphics
    src/animation.cpp
    src/capture_stats.cpp
    src/damage.cpp
    src/effect.cpp
    src/frame_driver.cpp
    src/hit_test.cpp
    src/image_asset.cpp
    src/image_decode_queue.cpp
    src/layer_cache.cpp
    src/paint_command.cpp
    src/path_geometry.cpp
    src/pointer_router.cpp
    src/vector_asset.cpp
    src/plot.cpp
    src/plot_feed.cpp
    src/render_telemetry.cpp
    src/scene_acceptance.cpp
    src/token_receipts.cpp)
add_library(Vellum::Graphics ALIAS vellum-graphics)

set_target_properties(vellum-graphics PROPERTIES
    EXPORT_NAME Graphics)

target_include_directories(vellum-graphics
    PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:include>)

target_compile_features(vellum-graphics PUBLIC cxx_std_20)
# image_decode_queue.cpp uses std::thread, std::mutex and
# std::condition_variable, so every consumer of the library needs the thread
# link contract, not just the tests.
find_package(Threads REQUIRED)
target_link_libraries(vellum-graphics
    PUBLIC Vellum::Foundation Vellum::Runtime Vellum::Value Threads::Threads)

if(APPLE)
    target_sources(vellum-graphics PRIVATE src/core_graphics_canvas.mm)
    target_link_libraries(vellum-graphics PRIVATE
        "-framework CoreGraphics"
        "-framework CoreText"
        "-framework Foundation")
endif()

if(VELLUM_HAS_SKIA_DAWN)
    file(RELATIVE_PATH _vellum_datadir_from_libdir
        "${CMAKE_INSTALL_FULL_LIBDIR}" "${CMAKE_INSTALL_FULL_DATADIR}")
    file(RELATIVE_PATH _vellum_build_datadir_from_provider_dir
        "${CMAKE_BINARY_DIR}"
        "${CMAKE_BINARY_DIR}/${CMAKE_INSTALL_DATADIR}")
    # The provider group is the only image that contains Skia-consuming
    # implementation objects. Keeping these objects beside the pinned Skia
    # definitions avoids a private Skia symbol crossing a dylib boundary.
    target_sources(${VELLUM_PROVIDER_CODE} PRIVATE
        src/dawn_bootstrap.cpp
        src/frame_trace.cpp
        src/image_decode.cpp
        src/skia_dawn_surface.cpp
        src/skia_raster_surface.cpp
        src/text_paragraph.cpp)
    target_include_directories(${VELLUM_PROVIDER_CODE} PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/include)
    target_compile_features(${VELLUM_PROVIDER_CODE} PRIVATE cxx_std_20)
    target_compile_definitions(${VELLUM_PROVIDER_CODE} PRIVATE
        VELLUM_HAS_SKIA_DAWN=1
        VELLUM_DATADIR_FROM_LIBDIR="${_vellum_datadir_from_libdir}"
        VELLUM_BUILD_DATADIR_FROM_PROVIDER_DIR="${_vellum_build_datadir_from_provider_dir}")
    # The frame trace bridge calls the framework adapter's vellum_native_trace_*
    # emitters, which exist only in a tracing build (it requires the mirror).
    # Without the option the object references none of them.
    if(VELLUM_ENABLE_TRACING AND VELLUM_ENABLE_MIRROR)
        target_compile_definitions(${VELLUM_PROVIDER_CODE} PRIVATE
            VELLUM_NATIVE_TRACE_BRIDGE=1)
    endif()
    target_link_libraries(${VELLUM_PROVIDER_CODE} PUBLIC Vellum::Graphics)
    if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
        target_link_libraries(vellum-skia-dawn-provider PUBLIC Vellum::Graphics)
    endif()
    # gpu-runtime's coordinator is the image's one Dawn proc-table installer;
    # Vellum's ABI v1 bootstrap forwards to it (src/dawn_bootstrap.cpp). It is
    # linked statically with hidden symbols, so this provider is its only copy.
    if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
        target_link_libraries(${VELLUM_PROVIDER_CODE} PRIVATE VellumGpuRuntime::DeviceProvider)
        vellum_ios_provider_link_whole(VellumGpuRuntime::DeviceProvider)
    else()
        target_link_libraries(${VELLUM_PROVIDER_CODE} PRIVATE
            "$<LINK_LIBRARY:WHOLE_ARCHIVE,VellumGpuRuntime::DeviceProvider>")
    endif()

    # Preserve the Vellum::Gpu binary identity for existing consumers. It is a
    # forwarding frontend; all GPU implementation symbols live in the group.
    if(CMAKE_SYSTEM_NAME STREQUAL "iOS")
        add_library(vellum-gpu STATIC src/gpu_frontend_anchor.cpp)
    else()
        add_library(vellum-gpu SHARED src/gpu_frontend_anchor.cpp)
    endif()
    add_library(Vellum::Gpu ALIAS vellum-gpu)

    set_target_properties(vellum-gpu PROPERTIES
        EXPORT_NAME Gpu
        MACOSX_RPATH ON
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})
    if(NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
        vellum_set_install_rpath(vellum-gpu "@loader_path")
    endif()

    target_include_directories(vellum-gpu
        PUBLIC
            $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
            $<INSTALL_INTERFACE:include>)
    target_compile_features(vellum-gpu PUBLIC cxx_std_20)
    # Preserve the installed consumer compile contract from the pre-provider
    # GPU target. Public headers and downstream feature gates use this marker.
    target_compile_definitions(vellum-gpu PUBLIC VELLUM_HAS_SKIA_DAWN=1)
    target_link_libraries(vellum-gpu
        PUBLIC Vellum::Graphics Vellum::SkiaDawnProvider)
    # Preserve the legacy direct-link ABI while the provider remains the sole
    # owner of the GPU implementation symbols. Mach-O needs an explicit
    # re-export; on ELF and PE the PUBLIC provider link above already reaches
    # every consumer.
    if(APPLE AND NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
        target_link_options(vellum-gpu PRIVATE
            "LINKER:-reexport_library,$<TARGET_FILE:vellum-skia-dawn-provider>")
    endif()
    add_custom_command(TARGET vellum-gpu POST_BUILD
        COMMAND "${CMAKE_COMMAND}" -E make_directory
            "${CMAKE_BINARY_DIR}/${CMAKE_INSTALL_DATADIR}/vellum/fonts"
        COMMAND "${CMAKE_COMMAND}" -E copy_directory
            "${PROJECT_SOURCE_DIR}/assets/fonts"
            "${CMAKE_BINARY_DIR}/${CMAKE_INSTALL_DATADIR}/vellum/fonts"
        VERBATIM)
endif()

if(VELLUM_BUILD_TESTS AND TARGET vellum-gpu)
    add_subdirectory(tests)
endif()
