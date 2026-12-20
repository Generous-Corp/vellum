set_property(GLOBAL APPEND PROPERTY VELLUM_FRAMEWORK_TEST_SOURCES gpu_diagnostics_test.cpp)
if(NOT CMAKE_SYSTEM_NAME MATCHES "^(Darwin|Linux|Windows)$")
    return()
endif()

function(vellum_add_gpu_diagnostics_test target)
    add_executable("${target}"
        "${PROJECT_SOURCE_DIR}/tools/framework-tests/gpu_diagnostics_test.cpp"
        "${PROJECT_SOURCE_DIR}/framework/core/render/src/gpu_diagnostics.cpp")
    target_include_directories("${target}" PRIVATE
        "${PROJECT_SOURCE_DIR}/framework/core/platform/include"
        "${PROJECT_SOURCE_DIR}/framework/core/render/include"
        "${PROJECT_SOURCE_DIR}/framework/core/runtime/include"
        "${PROJECT_SOURCE_DIR}/tools/framework-tests")
    if(TARGET vellum-tracing)
        target_link_libraries("${target}" PRIVATE vellum-tracing)
    endif()
endfunction()

vellum_add_gpu_diagnostics_test(vellum-gpu-diagnostics-test)
add_test(NAME vellum.framework.gpu-diagnostics-emission
    COMMAND vellum-gpu-diagnostics-test --cases emission)
add_test(NAME vellum.framework.gpu-diagnostics-unavailable
    COMMAND vellum-gpu-diagnostics-test --cases unavailable)
set_tests_properties(vellum.framework.gpu-diagnostics-unavailable
    PROPERTIES ENVIRONMENT "VELLUM_GPU_LOG_BRIDGE=on")

if(VELLUM_HAS_SKIA_DAWN)
    vellum_add_gpu_diagnostics_test(vellum-gpu-diagnostics-skia-test)
    target_compile_definitions(vellum-gpu-diagnostics-skia-test PRIVATE VELLUM_HAS_SKIA=1)
    target_include_directories(vellum-gpu-diagnostics-skia-test PRIVATE "${_vellum_skia_include}")
    # Use the locked archive so this test can drive Skia's private logging entry point.
    target_link_libraries(vellum-gpu-diagnostics-skia-test PRIVATE "${_vellum_skia_core}")

    # Skia's handler cannot be reset. Run each installation path in its own process.
    foreach(mode IN ITEMS disabled enabled occupied)
        add_test(NAME "vellum.framework.gpu-diagnostics-${mode}"
            COMMAND vellum-gpu-diagnostics-skia-test --cases "${mode}")
    endforeach()
    set_tests_properties(vellum.framework.gpu-diagnostics-disabled
        PROPERTIES ENVIRONMENT "VELLUM_GPU_LOG_BRIDGE=off")
    set_tests_properties(vellum.framework.gpu-diagnostics-enabled vellum.framework.gpu-diagnostics-occupied
        PROPERTIES ENVIRONMENT "VELLUM_GPU_LOG_BRIDGE=on")
endif()
