option(VELLUM_RMLUI_DAWN "Build the standalone Dawn render interface" OFF)
if(NOT VELLUM_RMLUI_DAWN)
    return()
endif()
if(NOT VELLUM_RMLUI_NATIVE)
    message(FATAL_ERROR "VELLUM_RMLUI_DAWN needs VELLUM_RMLUI_NATIVE=ON")
endif()
if(NOT TARGET VellumGpuRuntime::Device)
    set(GPU_RUNTIME_BUILD_TESTS OFF CACHE BOOL "" FORCE)
    set(GPU_RUNTIME_REQUIRE_DEVICE ON CACHE BOOL "" FORCE)
    add_subdirectory("${CMAKE_CURRENT_LIST_DIR}/../../gpu-runtime"
        "${CMAKE_CURRENT_BINARY_DIR}/gpu-runtime")
endif()
add_library(vellum-rmlui-dawn STATIC
    src/dawn_render_interface.cpp src/metal_effects.cpp)
add_library(VellumRmlUi::Dawn ALIAS vellum-rmlui-dawn)
set_target_properties(vellum-rmlui-dawn PROPERTIES
    EXPORT_NAME Dawn POSITION_INDEPENDENT_CODE ON)
target_compile_features(vellum-rmlui-dawn PUBLIC cxx_std_20)
target_include_directories(vellum-rmlui-dawn PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>)
target_link_libraries(vellum-rmlui-dawn PUBLIC RmlUi::Core VellumGpuRuntime::Device
    PRIVATE VellumGpuRuntime::Dawn)
vellum_rmlui_mark_runtime(vellum-rmlui-dawn native)
if(VELLUM_RMLUI_BUILD_TESTS)
    enable_testing()
    add_executable(vellum-rmlui-dawn-test tests/dawn_render_test.cpp)
    target_link_libraries(vellum-rmlui-dawn-test PRIVATE VellumRmlUi::Dawn VellumGpuRuntime::Dawn)
    add_test(NAME vellum.rmlui.dawn COMMAND vellum-rmlui-dawn-test)
    add_test(NAME vellum.rmlui.dawn-validation-control COMMAND vellum-rmlui-dawn-test --invalid)
    set_tests_properties(vellum.rmlui.dawn-validation-control PROPERTIES WILL_FAIL TRUE)
endif()
