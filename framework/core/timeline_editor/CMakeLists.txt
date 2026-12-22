add_library(vellum-timeline-editor STATIC src/viewport_projection.cpp)
add_library(vellum::timeline-editor ALIAS vellum-timeline-editor)
target_compile_features(vellum-timeline-editor PUBLIC cxx_std_20)
target_include_directories(vellum-timeline-editor PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:include>
    "${PROJECT_SOURCE_DIR}/framework/core/runtime/include")

if(VELLUM_BUILD_TESTS)
    add_executable(vellum-timeline-editor-test tests/timeline_editor_test.cpp)
    target_link_libraries(vellum-timeline-editor-test PRIVATE vellum::timeline-editor)
    if(TARGET vellum-tracing)
        target_link_libraries(vellum-timeline-editor-test PRIVATE vellum-tracing)
    endif()
    add_test(NAME vellum.timeline-editor COMMAND vellum-timeline-editor-test)
endif()
