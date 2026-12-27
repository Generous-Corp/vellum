# vellum-gpu-adapter-probe: the probe `vellum diagnose-gpu` runs. It ships in
# the SDK's bin/ beside vellum-app-host (scripts/build_sdk_artifact.py).
add_library(vellum-gpu-adapter-probe-rules STATIC adapter_probe.cpp)
target_compile_features(vellum-gpu-adapter-probe-rules PUBLIC cxx_std_20)
target_include_directories(vellum-gpu-adapter-probe-rules PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
target_link_libraries(vellum-gpu-adapter-probe-rules PUBLIC Vellum::Gpu)
set_target_properties(vellum-gpu-adapter-probe-rules PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})

add_executable(vellum-gpu-adapter-probe main.cpp)
target_compile_features(vellum-gpu-adapter-probe PRIVATE cxx_std_20)
target_link_libraries(vellum-gpu-adapter-probe PRIVATE
    vellum-gpu-adapter-probe-rules
    Vellum::Gpu
    Vellum::DawnHeaders)
set_target_properties(vellum-gpu-adapter-probe PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
if(APPLE)
    vellum_set_install_rpath(vellum-gpu-adapter-probe
        "@executable_path/../lib" "@executable_path/../Frameworks")
else()
    # vellum_set_install_rpath writes this as $ORIGIN on Linux.
    vellum_set_install_rpath(vellum-gpu-adapter-probe
        "@executable_path/../${CMAKE_INSTALL_LIBDIR}")
endif()

install(TARGETS vellum-gpu-adapter-probe
    RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}")
# Windows has no rpath: every DLL the probe loads is installed beside it, the
# mirror's too, so it runs from the SDK as it is.
if(WIN32)
    install(FILES "$<TARGET_RUNTIME_DLLS:vellum-gpu-adapter-probe>"
        DESTINATION "${CMAKE_INSTALL_BINDIR}")
endif()

if(VELLUM_BUILD_TESTS)
    add_executable(vellum-gpu-adapter-probe-rules-test tests/adapter_probe_test.cpp)
    target_link_libraries(vellum-gpu-adapter-probe-rules-test PRIVATE vellum-gpu-adapter-probe-rules)
    set_target_properties(vellum-gpu-adapter-probe-rules-test PROPERTIES
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
    add_test(NAME vellum.gpu-adapter-probe-rules COMMAND vellum-gpu-adapter-probe-rules-test)

    # The real probe on this host, read through vellum_cli's own parser, plus
    # its negative control. A host with no GPU adapter reports a skip.
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    add_test(NAME vellum.gpu-adapter-probe
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/test_gpu_adapter_probe.py"
            "$<TARGET_FILE:vellum-gpu-adapter-probe>")
    set_tests_properties(vellum.gpu-adapter-probe PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0"
        SKIP_RETURN_CODE 77)
endif()
