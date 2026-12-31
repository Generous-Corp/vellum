# The parts of the application host that need no window system, on the
# framework's QuickJS engine. macOS builds them too, to run the same tests on
# both engines, but its own host stays the one that ships. Nothing installs this.
add_library(vellum-app-host-portable STATIC
    ../application_files.cpp
    ../atomic_file.cpp
    ../component_registry.cpp
    ../grapheme_portable.cpp
    ../options.cpp
    ../text_semantics.mm)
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

foreach(_test IN ITEMS files steps)
    set(_target "vellum-app-host-quickjs-${_test}-test")
    if(_test STREQUAL "files")
        add_executable("${_target}" ../tests/application_files_test.cpp)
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
