# The application runtime for hosts without JavaScriptCore: the tree builder and
# JsApplication on the framework's QuickJS engine. It is a separate library with
# the same interface as vellum-authoring, which stays the macOS implementation;
# no binary may link both. The Linux and Windows application host holds it. The
# tests build it on macOS too, where the two engines are compared.
add_library(vellum-authoring-quickjs STATIC
    ../src/application_json.cpp
    ../src/js_application_quickjs.cpp
    ../src/rendered_tree_materializer.mm
    ../src/service_bridge.cpp
    ../src/tree_dump.cpp)
set_source_files_properties(../src/rendered_tree_materializer.mm PROPERTIES LANGUAGE CXX)
target_include_directories(vellum-authoring-quickjs
    PUBLIC ../include
    PRIVATE ../src ${_vellum_mirror_public_includes}
        "${VELLUM_MIRROR_BUILD_INFO_DIR}" "${VELLUM_MIRROR_CHOC_ROOT}")
target_link_libraries(vellum-authoring-quickjs
    PUBLIC Vellum::Graphics Vellum::MirrorView_script)
# Every object that includes framework headers must agree on the trace switch.
if(TARGET vellum-tracing)
    target_link_libraries(vellum-authoring-quickjs PRIVATE vellum-tracing)
endif()
set_target_properties(vellum-authoring-quickjs PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})

if(NOT VELLUM_BUILD_TESTS)
    return()
endif()

function(_vellum_quickjs_test name source)
    set(_target "vellum-authoring-quickjs-${name}-test")
    add_executable("${_target}" "../tests/${source}")
    target_include_directories("${_target}" PRIVATE ../src)
    target_link_libraries("${_target}" PRIVATE vellum-authoring-quickjs)
    set_target_properties("${_target}" PROPERTIES
        CXX_STANDARD 20
        CXX_STANDARD_REQUIRED ON
        MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
        BUILD_RPATH "$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
endfunction()

_vellum_quickjs_test(json application_json_test.cpp)
_vellum_quickjs_test(tree rendered_tree_materializer_test.cpp)
target_compile_definitions(vellum-authoring-quickjs-tree-test PRIVATE
    VELLUM_VECTOR_FIXTURE_DIR="${PROJECT_SOURCE_DIR}/fixtures/vector-assets")
_vellum_quickjs_test(application js_application_test.cpp)
_vellum_quickjs_test(engine js_application_engine_test.cpp)
_vellum_quickjs_test(phase3 phase3_fixture_test.cpp)
target_compile_definitions(vellum-authoring-quickjs-phase3-test PRIVATE
    VELLUM_TEST_RUNTIME="native-quickjs")

add_test(NAME vellum.authoring-quickjs.json COMMAND vellum-authoring-quickjs-json-test)
add_test(NAME vellum.authoring-quickjs.tree COMMAND vellum-authoring-quickjs-tree-test)
add_test(NAME vellum.authoring-quickjs.application COMMAND vellum-authoring-quickjs-application-test)
add_test(NAME vellum.authoring-quickjs.engine COMMAND vellum-authoring-quickjs-engine-test)
# The root checks that a bundle that was named exists.
if(VELLUM_AUTHORING_TEST_BUNDLE)
    add_test(NAME vellum.authoring-quickjs.ui-bundle
        COMMAND vellum-authoring-quickjs-application-test "${VELLUM_AUTHORING_TEST_BUNDLE}")
endif()
if(VELLUM_PHASE3_TEST_BUNDLE)
    add_test(NAME vellum.authoring-quickjs.phase3-fixture
        COMMAND vellum-authoring-quickjs-phase3-test "${VELLUM_PHASE3_TEST_BUNDLE}")
endif()
