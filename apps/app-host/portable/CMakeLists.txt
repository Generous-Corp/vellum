# The application host for Linux and Windows, on the framework's QuickJS engine.
# macOS builds the parts that need no window system, to run the same tests on
# both engines, but its own host stays the one that ships.
add_library(vellum-app-host-portable STATIC
    ../application_files.cpp
    ../component_registry.cpp
    ../grapheme_portable.cpp
    ../headless.cpp
    ../options.cpp
    ../packaged_application.cpp
    ../pointer_events.cpp
    ../text_semantics.mm
    ../window_session.cpp)
set_source_files_properties(../text_semantics.mm PROPERTIES LANGUAGE CXX)
target_include_directories(vellum-app-host-portable
    PUBLIC ..
    PRIVATE "${PROJECT_SOURCE_DIR}/authoring/src"
        "${PROJECT_SOURCE_DIR}/framework/core/canvas/include")
target_link_libraries(vellum-app-host-portable
    PUBLIC vellum-authoring-quickjs Vellum::Gpu
    PRIVATE Vellum::ComponentAbi Vellum::DawnHeaders Vellum::MirrorCanvas ${CMAKE_DL_LIBS})
set_target_properties(vellum-app-host-portable PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})

add_executable(vellum-app-host-quickjs main.cpp)
target_link_libraries(vellum-app-host-quickjs PRIVATE vellum-app-host-portable)
if(NOT APPLE)
    target_sources(vellum-app-host-quickjs PRIVATE ../sdl_window.cpp)
    target_link_libraries(vellum-app-host-quickjs PRIVATE SDL3-static Vellum::DawnHeaders)
    if(WIN32)
        # An application started from the desktop opens no console window. What
        # it writes still reaches a program that started it with its own pipes.
        target_link_options(vellum-app-host-quickjs PRIVATE
            "/SUBSYSTEM:WINDOWS" "/ENTRY:wmainCRTStartup")
    endif()
endif()
# A packaged Linux application has its libraries in lib, beside the program.
set_target_properties(vellum-app-host-quickjs PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "\$ORIGIN/lib;$<TARGET_FILE_DIR:vellum-gpu>;$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
if(VELLUM_ENABLE_DESKTOP_APPLICATION)
    # An SDK installs it under the name the commands look for.
    set_target_properties(vellum-app-host-quickjs PROPERTIES OUTPUT_NAME vellum-app-host)
    vellum_set_install_rpath(vellum-app-host-quickjs "@executable_path/lib"
        "@executable_path/../${CMAKE_INSTALL_LIBDIR}" "@executable_path/../mirror/lib")
    install(TARGETS vellum-app-host-quickjs RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}")
    if(WIN32)
        install(FILES "$<TARGET_RUNTIME_DLLS:vellum-app-host-quickjs>"
            DESTINATION "${CMAKE_INSTALL_BINDIR}")
    endif()
endif()
if(NOT VELLUM_BUILD_TESTS)
    return()
endif()

foreach(_test IN ITEMS files packaged session steps)
    set(_target "vellum-app-host-quickjs-${_test}-test")
    if(_test STREQUAL "files")
        add_executable("${_target}" ../tests/application_files_test.cpp)
    elseif(_test STREQUAL "packaged")
        add_executable("${_target}" ../tests/packaged_application_test.cpp)
    elseif(_test STREQUAL "session")
        add_executable("${_target}" ../tests/window_session_test.cpp)
    else()
        add_executable("${_target}" ../tests/text_semantics_test.cpp)
    endif()
    target_link_libraries("${_target}" PRIVATE vellum-app-host-portable)
    set_target_properties("${_target}" PROPERTIES
        CXX_STANDARD 20
        CXX_STANDARD_REQUIRED ON
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>;$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
    add_test(NAME "vellum.app-host-quickjs.${_test}" COMMAND "${_target}")
endforeach()

add_library(vellum-sheen-component-quickjs MODULE ../tests/sheen_component.cpp)
target_link_libraries(vellum-sheen-component-quickjs PRIVATE Vellum::ComponentAbi)
set_target_properties(vellum-sheen-component-quickjs PROPERTIES
    CXX_VISIBILITY_PRESET hidden)

find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
if(CMAKE_SYSTEM_NAME STREQUAL "Darwin")
    set(_backend Metal)
elseif(WIN32)
    set(_backend D3D12)
else()
    set(_backend Vulkan)
endif()
add_test(NAME vellum.app-host-quickjs.headless
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/../test_headless_host.py"
        "$<TARGET_FILE:vellum-app-host-quickjs>" "${_backend}"
        "$<TARGET_FILE:vellum-sheen-component-quickjs>" --no-window-code)
add_test(NAME vellum.app-host-quickjs.manual-clock-capture
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/../test_manual_clock_capture.py"
        "$<TARGET_FILE:vellum-app-host-quickjs>")
set_tests_properties(vellum.app-host-quickjs.headless vellum.app-host-quickjs.manual-clock-capture
    PROPERTIES ENVIRONMENT "MTL_DEBUG_LAYER=0")
if(NOT APPLE)
    add_test(NAME vellum.app-host-quickjs.window
        COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/../test_app_window.py"
            "$<TARGET_FILE:vellum-app-host-quickjs>" "${_backend}")
    add_test(NAME vellum.app-host-quickjs.commands
        COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/../test_desktop_commands.py"
            "$<TARGET_FILE:vellum-app-host-quickjs>" "$<TARGET_FILE_DIR:vellum-app-host-quickjs>"
            "$<TARGET_FILE_DIR:vellum-gpu>" "$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
    # The Linux workflow runs the tests of this label on a virtual display, where
    # one test at a time has the pointer and the keyboard.
    set_tests_properties(vellum.app-host-quickjs.commands vellum.app-host-quickjs.window PROPERTIES
        SKIP_RETURN_CODE 77 LABELS "linux-host" TIMEOUT 300 RESOURCE_LOCK vellum-x11-display)
endif()
