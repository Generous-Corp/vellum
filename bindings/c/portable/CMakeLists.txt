# The C interface on the framework's QuickJS engine, for Linux and Windows.
# macOS builds it too, to run the same test on both engines, but the library
# next door stays the one that ships. Nothing installs this one.
enable_language(C)

add_library(vellum-host-c-quickjs SHARED ../src/vellum_host.cpp)
set_target_properties(vellum-host-c-quickjs PROPERTIES
    OUTPUT_NAME vellum-host-c
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN ON
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>;$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
target_include_directories(vellum-host-c-quickjs PUBLIC ../include)
target_compile_definitions(vellum-host-c-quickjs PRIVATE VELLUM_HOST_BUILD)
target_link_libraries(vellum-host-c-quickjs PRIVATE
    vellum-authoring-quickjs
    Vellum::Gpu
    Vellum::DawnHeaders)
# The libraries linked in keep their symbols to themselves.
if(APPLE)
    target_link_options(vellum-host-c-quickjs PRIVATE "LINKER:-exported_symbol,_vellum_host_*")
elseif(NOT WIN32)
    # The C++ library marks the templates it instantiates here for export.
    file(WRITE "${CMAKE_CURRENT_BINARY_DIR}/vellum-host-c.map"
        "{ global: vellum_host_*; local: *; };\n")
    target_link_options(vellum-host-c-quickjs PRIVATE
        "LINKER:--version-script=${CMAKE_CURRENT_BINARY_DIR}/vellum-host-c.map")
endif()

function(_vellum_host_c_test_settings target)
    target_link_libraries("${target}" PRIVATE vellum-host-c-quickjs)
    set_target_properties("${target}" PROPERTIES
        C_STANDARD 11
        C_STANDARD_REQUIRED ON
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>;$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
    if(MSVC)
        target_compile_options("${target}" PRIVATE /experimental:c11atomics)
    else()
        target_compile_options("${target}" PRIVATE -Wall -Wextra -Werror -pedantic)
    endif()
endfunction()

set(_fixture "${PROJECT_SOURCE_DIR}/packages/vellum-swift/Fixtures/host-proof-app.js")
add_executable(vellum-host-c-quickjs-test ../tests/vellum_host_c_test.c)
_vellum_host_c_test_settings(vellum-host-c-quickjs-test)
add_test(NAME vellum.app-host-quickjs.c-interface
    COMMAND vellum-host-c-quickjs-test "${_fixture}")
set_tests_properties(vellum.app-host-quickjs.c-interface PROPERTIES
    ENVIRONMENT "MTL_DEBUG_LAYER=0")

if(NOT APPLE)
    add_executable(vellum-host-c-quickjs-window-test ../tests/vellum_host_window_test.c)
    _vellum_host_c_test_settings(vellum-host-c-quickjs-window-test)
    if(NOT WIN32)
        find_package(X11 REQUIRED)
        target_link_libraries(vellum-host-c-quickjs-window-test PRIVATE X11::X11)
    endif()
    add_test(NAME vellum.app-host-quickjs.c-window
        COMMAND vellum-host-c-quickjs-window-test "${_fixture}")
    # The Linux workflow runs the tests of this label on a virtual display.
    set_tests_properties(vellum.app-host-quickjs.c-window PROPERTIES
        SKIP_RETURN_CODE 77 LABELS "linux-host" TIMEOUT 180 RESOURCE_LOCK vellum-x11-display)
endif()

find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
add_test(NAME vellum.app-host-quickjs.c-exports
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/../tests/check_exports.py"
        "$<TARGET_FILE:vellum-host-c-quickjs>"
        "${CMAKE_CURRENT_SOURCE_DIR}/../include/vellum/c/vellum_host.h")
