add_executable(vellum-gpu-native MACOSX_BUNDLE
    main.mm)

target_compile_features(vellum-gpu-native PRIVATE cxx_std_20)
target_link_libraries(vellum-gpu-native PRIVATE
    Vellum::Gpu
    Vellum::DawnHeaders
    "-framework Cocoa"
    "-framework Metal"
    "-framework QuartzCore")
target_include_directories(vellum-gpu-native PRIVATE "${PROJECT_SOURCE_DIR}/apps")

set_target_properties(vellum-gpu-native PROPERTIES
    MACOSX_BUNDLE_BUNDLE_NAME "Vellum GPU Proof"
    MACOSX_BUNDLE_GUI_IDENTIFIER "dev.vellum.gpu-proof"
    MACOSX_BUNDLE_SHORT_VERSION_STRING "${PROJECT_VERSION}"
    MACOSX_BUNDLE_BUNDLE_VERSION "1"
    OSX_ARCHITECTURES arm64
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")

if(VELLUM_BUILD_TESTS)
    add_test(NAME vellum.gpu-native
        COMMAND $<TARGET_FILE:vellum-gpu-native> --self-test)
    # The self-test takes under a second; its own watchdog fails it after
    # 120 s, naming the step that hung. The timeout is the backstop if the
    # watchdog itself cannot run.
    set_tests_properties(vellum.gpu-native PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0"
        TIMEOUT 300)
    # The watchdog itself: with one step made to hang, the self-test exits 124
    # and names that step. A stalled step starts the deadline when it is
    # reached, so the 1 ms deadline cannot expire in an earlier step however
    # slowly a loaded host runs them. The hung step is the first named one.
    add_test(NAME vellum.gpu-native-watchdog
        COMMAND "${CMAKE_COMMAND}"
            -DTEST_EXECUTABLE=$<TARGET_FILE:vellum-gpu-native>
            -DTEST_ARGUMENT=--self-test
            "-DTEST_ENVIRONMENT=MTL_DEBUG_LAYER=0|VELLUM_GPU_NATIVE_SELF_TEST_DEADLINE_MS=1|VELLUM_GPU_NATIVE_SELF_TEST_STALL=registering the Dawn bootstrap"
            -DEXPECTED_EXIT=124
            "-DEXPECTED_OUTPUT=stuck in: registering the Dawn bootstrap"
            -P "${PROJECT_SOURCE_DIR}/cmake/CheckExitAndOutput.cmake")
    set_tests_properties(vellum.gpu-native-watchdog PROPERTIES TIMEOUT 60)
endif()
