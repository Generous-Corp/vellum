# The parts of the application host that need no window system, on the
# framework's QuickJS engine. macOS builds them too, to run the same tests on
# both engines, but its own host stays the one that ships. Nothing installs this.
add_library(vellum-app-host-portable STATIC
    ../grapheme_portable.cpp
    ../text_semantics.mm)
set_source_files_properties(../text_semantics.mm PROPERTIES LANGUAGE CXX)
target_include_directories(vellum-app-host-portable
    PUBLIC ..
    PRIVATE "${PROJECT_SOURCE_DIR}/authoring/src"
        "${PROJECT_SOURCE_DIR}/framework/core/canvas/include")
target_link_libraries(vellum-app-host-portable
    PUBLIC vellum-authoring-quickjs
    PRIVATE Vellum::MirrorCanvas)
set_target_properties(vellum-app-host-portable PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET})

add_executable(vellum-app-host-quickjs-steps-test ../tests/text_semantics_test.cpp)
target_link_libraries(vellum-app-host-quickjs-steps-test PRIVATE vellum-app-host-portable)
set_target_properties(vellum-app-host-quickjs-steps-test PROPERTIES
    CXX_STANDARD 20
    CXX_STANDARD_REQUIRED ON
    MACOSX_DEPLOYMENT_TARGET ${VELLUM_MACOS_DEPLOYMENT_TARGET}
    BUILD_RPATH "$<TARGET_FILE_DIR:vellum-skia-dawn-provider>")
add_test(NAME vellum.app-host-quickjs.steps COMMAND vellum-app-host-quickjs-steps-test)
