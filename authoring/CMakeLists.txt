add_library(vellum-authoring SHARED
    src/application_json.cpp
    src/js_application.mm
    src/rendered_tree_materializer.mm
    src/service_bridge.cpp
    src/tree_dump.cpp)
add_library(Vellum::Authoring ALIAS vellum-authoring)
# Portable C++. It keeps the name it had as Objective-C++ so that its history
# and review diffs stay readable.
set_source_files_properties(src/rendered_tree_materializer.mm PROPERTIES LANGUAGE CXX)

set_target_properties(vellum-authoring PROPERTIES
    EXPORT_NAME Authoring
    MACOSX_RPATH ON
    INSTALL_RPATH "@loader_path")

target_include_directories(vellum-authoring
    PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:include>)
target_compile_features(vellum-authoring PUBLIC cxx_std_20)
target_compile_options(vellum-authoring PRIVATE -fobjc-arc)
target_link_libraries(vellum-authoring
    PUBLIC Vellum::Graphics
    PRIVATE
        "-framework Foundation"
        "-framework JavaScriptCore")

# vellum-graphics is a static archive that vellum-skia-dawn-provider also
# embeds. Exporting its functions from this dylib as well would define each of
# them in two images of one process, so they stay internal here: authoring
# code calls its own copy, and a consumer that uses vellum::graphics links
# Vellum::Graphics itself (it is a PUBLIC dependency).
if(APPLE)
    target_link_options(vellum-authoring PRIVATE
        "LINKER:-unexported_symbol,__ZN6vellum8graphics*"
        "LINKER:-unexported_symbol,__ZNK6vellum8graphics*")
endif()

if(VELLUM_BUILD_TESTS)
    add_executable(vellum-application-json-test tests/application_json_test.cpp)
    target_include_directories(vellum-application-json-test PRIVATE src)
    target_link_libraries(vellum-application-json-test PRIVATE Vellum::Authoring)
    add_test(NAME vellum.application-json COMMAND vellum-application-json-test)

    add_executable(vellum-application-json-foundation-test
        tests/application_json_foundation_test.mm)
    target_include_directories(vellum-application-json-foundation-test PRIVATE src)
    target_compile_options(vellum-application-json-foundation-test PRIVATE -fobjc-arc)
    target_link_libraries(vellum-application-json-foundation-test PRIVATE
        Vellum::Authoring "-framework Foundation")
    add_test(NAME vellum.application-json-foundation
        COMMAND vellum-application-json-foundation-test)

    add_executable(vellum-authoring-engine-test tests/js_application_engine_test.cpp)
    target_link_libraries(vellum-authoring-engine-test PRIVATE Vellum::Authoring)
    add_test(NAME vellum.authoring-engine COMMAND vellum-authoring-engine-test)

    add_executable(vellum-clock-and-source-test
        tests/clock_and_source_test.cpp)
    target_include_directories(vellum-clock-and-source-test PRIVATE src)
    target_link_libraries(vellum-clock-and-source-test PRIVATE Vellum::Authoring)
    add_test(NAME vellum.clock-and-source COMMAND vellum-clock-and-source-test)

    add_executable(vellum-service-bridge-test
        tests/service_bridge_test.cpp)
    target_link_libraries(vellum-service-bridge-test PRIVATE Vellum::Authoring)
    add_test(NAME vellum.service-bridge COMMAND vellum-service-bridge-test)

    add_executable(vellum-rendered-tree-materializer-test
        tests/rendered_tree_materializer_test.cpp)
    target_include_directories(vellum-rendered-tree-materializer-test
        PRIVATE src)
    target_compile_definitions(vellum-rendered-tree-materializer-test PRIVATE
        VELLUM_VECTOR_FIXTURE_DIR="${PROJECT_SOURCE_DIR}/fixtures/vector-assets")
    target_link_libraries(
        vellum-rendered-tree-materializer-test PRIVATE Vellum::Authoring)
    add_test(
        NAME vellum.rendered-tree-materializer
        COMMAND vellum-rendered-tree-materializer-test)

    if(TARGET vellum-scene-capture-harness)
        add_executable(vellum-token-theme-gpu-test
            tests/token_theme_gpu_test.cpp)
        target_include_directories(vellum-token-theme-gpu-test PRIVATE src)
        target_link_libraries(vellum-token-theme-gpu-test PRIVATE
            Vellum::Authoring vellum-scene-capture-harness)
        set_target_properties(vellum-token-theme-gpu-test PROPERTIES
            MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
            BUILD_RPATH "$<TARGET_FILE_DIR:vellum-gpu>")
        add_test(NAME vellum.gpu.token-theme
            COMMAND vellum-token-theme-gpu-test)
        set_tests_properties(vellum.gpu.token-theme PROPERTIES
            SKIP_RETURN_CODE 77)
    endif()
endif()

add_subdirectory(design_pipeline)
