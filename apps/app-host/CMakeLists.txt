add_library(vellum-application-host STATIC
    application_files.cpp
    atomic_file.cpp
    grapheme_mac.mm
    headless.cpp
    main.mm
    macos_accessibility.mm
    options.cpp
    pointer_events.cpp
    text_semantics.mm
    component_registry.cpp)
# Portable C++ that keeps the name it had as Objective-C++, for its history.
set_source_files_properties(text_semantics.mm PROPERTIES LANGUAGE CXX)

target_compile_features(vellum-application-host PUBLIC cxx_std_20)
target_compile_options(vellum-application-host PRIVATE -fobjc-arc)
target_link_libraries(vellum-application-host PRIVATE
    Vellum::Authoring
    Vellum::ComponentAbi
    Vellum::Gpu
    Vellum::DawnHeaders
    "-framework Cocoa"
    "-framework Metal"
    "-framework QuartzCore")


add_library(Vellum::ApplicationHost ALIAS vellum-application-host)
set_target_properties(vellum-application-host PROPERTIES EXPORT_NAME ApplicationHost)
target_include_directories(vellum-application-host PUBLIC
    "$<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>"
    "$<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>"
    PRIVATE "${PROJECT_SOURCE_DIR}/authoring/src")
install(FILES include/vellum/app_host/application_host.hpp
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/vellum/app_host")
add_executable(vellum-app-host main.cpp)
target_link_libraries(vellum-app-host PRIVATE vellum-application-host)

set_target_properties(vellum-app-host PROPERTIES
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-authoring>;$<TARGET_FILE_DIR:vellum-gpu>"
    INSTALL_RPATH "@executable_path/../lib;@executable_path/../Frameworks")

install(TARGETS vellum-app-host
    RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}")

if(VELLUM_BUILD_TESTS)
    add_executable(vellum-embedded-view-test test_embedded_view.mm)
    target_compile_options(vellum-embedded-view-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-embedded-view-test PRIVATE Vellum::ApplicationHost)
    add_test(NAME vellum.app-host-embedded-view COMMAND vellum-embedded-view-test)
    add_executable(vellum-app-host-steps-test tests/text_semantics_test.cpp)
    target_include_directories(vellum-app-host-steps-test PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")
    target_link_libraries(vellum-app-host-steps-test PRIVATE
        Vellum::ApplicationHost
        Vellum::Authoring)
    add_test(NAME vellum.app-host-steps COMMAND vellum-app-host-steps-test)
    add_executable(vellum-app-host-files-test tests/application_files_test.cpp)
    target_include_directories(vellum-app-host-files-test PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")
    target_link_libraries(vellum-app-host-files-test PRIVATE
        Vellum::ApplicationHost
        Vellum::Authoring)
    add_test(NAME vellum.app-host-files COMMAND vellum-app-host-files-test)
    add_executable(vellum-application-host-header-consumer-test
        tests/application_host_header_consumer.cpp)
    target_link_libraries(vellum-application-host-header-consumer-test
        PRIVATE Vellum::ApplicationHost)
    add_test(NAME vellum.app-host-header-consumer
        COMMAND vellum-application-host-header-consumer-test)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    add_test(NAME vellum.app-host-manual-clock-capture
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/test_manual_clock_capture.py"
            "$<TARGET_FILE:vellum-app-host>")
    set_tests_properties(vellum.app-host-manual-clock-capture PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0")
    add_test(NAME vellum.app-host-visual-fixtures
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/test_visual_fixtures.py"
            "$<TARGET_FILE:vellum-app-host>")
    set_tests_properties(vellum.app-host-visual-fixtures PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0")
    # The browser is resolved when the test runs, so a pin supplied or an
    # escape hatch enabled after configure still reaches the test. With no
    # browser named it reports a skip; a named browser that does not resolve
    # fails.
    add_test(NAME vellum.app-host-agent-workflow
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/test_agent_workflow.py"
            "$<TARGET_FILE:vellum-app-host>")
    set_tests_properties(vellum.app-host-agent-workflow PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0"
        SKIP_RETURN_CODE 77)
    find_program(VELLUM_NODE_EXECUTABLE NAMES node)
    if(VELLUM_NODE_EXECUTABLE AND
       EXISTS "${PROJECT_SOURCE_DIR}/packages/vellum-ui/node_modules/esbuild")
        add_test(NAME vellum.app-host-text-ime-accessibility
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/test_text_semantics.py"
                "$<TARGET_FILE:vellum-app-host>"
                "${PROJECT_SOURCE_DIR}"
                "${VELLUM_NODE_EXECUTABLE}")
        set_tests_properties(vellum.app-host-text-ime-accessibility PROPERTIES
            ENVIRONMENT "MTL_DEBUG_LAYER=0")
        add_test(NAME vellum.app-host-canvas-asset
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/test_html_import_geometry.py"
                "$<TARGET_FILE:vellum-app-host>"
                "${VELLUM_NODE_EXECUTABLE}" --canvas-only)
        set_tests_properties(vellum.app-host-canvas-asset PROPERTIES
            ENVIRONMENT "MTL_DEBUG_LAYER=0"
            SKIP_RETURN_CODE 77)
        add_test(NAME vellum.app-host-design-anchor-dump
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/test_design_anchor_dump.py"
                "$<TARGET_FILE:vellum-app-host>"
                "${PROJECT_SOURCE_DIR}"
                "${VELLUM_NODE_EXECUTABLE}")
        set_tests_properties(vellum.app-host-design-anchor-dump PROPERTIES
            ENVIRONMENT "MTL_DEBUG_LAYER=0")
        # Chrome is resolved when the test runs, since CI installs its pinned
        # browser after configuring. Without any browser the test reports a
        # skip; a named browser that does not resolve fails.
        add_test(NAME vellum.app-host-html-import-geometry
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/test_html_import_geometry.py"
                "$<TARGET_FILE:vellum-app-host>"
                "${VELLUM_NODE_EXECUTABLE}")
        set_tests_properties(vellum.app-host-html-import-geometry PROPERTIES
            ENVIRONMENT "MTL_DEBUG_LAYER=0"
            SKIP_RETURN_CODE 77)
        add_test(NAME vellum.app-host-claude-design-import
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/test_claude_design_import.py"
                "$<TARGET_FILE:vellum-app-host>"
                "${VELLUM_NODE_EXECUTABLE}")
        set_tests_properties(vellum.app-host-claude-design-import PROPERTIES
            ENVIRONMENT "MTL_DEBUG_LAYER=0"
            SKIP_RETURN_CODE 77)
        add_test(NAME vellum.app-host-html-import-pixels
            COMMAND "${Python3_EXECUTABLE}"
                "${CMAKE_CURRENT_SOURCE_DIR}/test_html_import_pixels.py"
                "$<TARGET_FILE:vellum-app-host>"
                "${VELLUM_NODE_EXECUTABLE}")
        set_tests_properties(vellum.app-host-html-import-pixels PROPERTIES
            ENVIRONMENT "MTL_DEBUG_LAYER=0"
            SKIP_RETURN_CODE 77)
    endif()
endif()

if(VELLUM_BUILD_TESTS AND VELLUM_AUTHORING_TEST_BUNDLE)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    find_program(VELLUM_NODE_EXECUTABLE NAMES node)
    add_test(NAME vellum.app-host
        COMMAND vellum-app-host
            --bundle "${VELLUM_AUTHORING_TEST_BUNDLE}"
            --self-test
            --press native-increment
            --focus native-title-input
            --input native-title-input "Native board"
            --key native-title-input Enter
            --compose native-title-input "日本語"
            --assert-accessibility native-title-input
                "{\"label\":\"Board title\",\"role\":\"text-field\",\"value\":\"Native board日本語\"}")
    set_tests_properties(vellum.app-host PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0")
    add_test(NAME vellum.app-host-state-persistence
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/test_state_persistence.py"
            "$<TARGET_FILE:vellum-app-host>"
            "${VELLUM_AUTHORING_TEST_BUNDLE}")
    set_tests_properties(vellum.app-host-state-persistence PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0")
endif()

if(VELLUM_BUILD_TESTS AND VELLUM_PHASE3_TEST_BUNDLE)
    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    add_test(NAME vellum.app-host-phase3-scenario
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/test_phase3_scenario.py"
            "$<TARGET_FILE:vellum-app-host>"
            "${PROJECT_SOURCE_DIR}"
            "${VELLUM_PHASE3_TEST_BUNDLE}")
    set_tests_properties(vellum.app-host-phase3-scenario PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0")
endif()

if(VELLUM_BUILD_TESTS)
    add_executable(vellum-macos-accessibility-test
        macos_accessibility.mm
        tests/macos_accessibility_test.mm)
    target_compile_options(vellum-macos-accessibility-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-macos-accessibility-test PRIVATE
        Vellum::Authoring
        "-framework Cocoa")
    add_test(NAME vellum.macos-accessibility
        COMMAND vellum-macos-accessibility-test)

    add_library(vellum-unterminated-component MODULE
        tests/unterminated_component.cpp)
    target_link_libraries(vellum-unterminated-component PRIVATE Vellum::ComponentAbi)
    set_target_properties(vellum-unterminated-component PROPERTIES
        PREFIX ""
        CXX_VISIBILITY_PRESET hidden)
    add_library(vellum-unterminated-text-component MODULE
        tests/unterminated_text_component.cpp)
    target_link_libraries(vellum-unterminated-text-component PRIVATE Vellum::ComponentAbi)
    set_target_properties(vellum-unterminated-text-component PROPERTIES
        PREFIX ""
        CXX_VISIBILITY_PRESET hidden)

    find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)
    add_test(NAME vellum.app-host-headless
        COMMAND "${Python3_EXECUTABLE}"
            "${CMAKE_CURRENT_SOURCE_DIR}/test_headless_host.py"
            "$<TARGET_FILE:vellum-app-host>" Metal
            "$<TARGET_FILE:vellum-sheen-component>")
    set_tests_properties(vellum.app-host-headless PROPERTIES
        ENVIRONMENT "MTL_DEBUG_LAYER=0")

    add_library(vellum-sheen-component MODULE
        tests/sheen_component.cpp)
    target_link_libraries(vellum-sheen-component PRIVATE Vellum::ComponentAbi)
    set_target_properties(vellum-sheen-component PROPERTIES
        PREFIX ""
        CXX_VISIBILITY_PRESET hidden)

    add_executable(vellum-component-registry-test
        component_registry.cpp
        tests/component_registry_test.cpp)
    target_include_directories(vellum-component-registry-test PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}")
    target_link_libraries(vellum-component-registry-test PRIVATE
        Vellum::ComponentAbi
        Vellum::Graphics
        ${CMAKE_DL_LIBS})
    add_test(NAME vellum.component-registry-bounds
        COMMAND vellum-component-registry-test
            "$<TARGET_FILE:vellum-unterminated-component>"
            "$<TARGET_FILE:vellum-unterminated-text-component>"
            "$<TARGET_FILE:vellum-sheen-component>")
endif()
