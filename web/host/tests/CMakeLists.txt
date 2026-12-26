# Node tests of the browser view library. They need no browser.

function(vellum_add_web_view_test name)
    string(REPLACE "-" "_" _source "${name}")
    add_executable(vellum-web-${name}-test ${_source}_test.cpp)
    target_link_libraries(vellum-web-${name}-test PRIVATE vellum-web-view)
    target_link_options(vellum-web-${name}-test PRIVATE
        "-sENVIRONMENT=node" "-sALLOW_MEMORY_GROWTH=1" "-sEXIT_RUNTIME=1" "-sASSERTIONS=1")
    add_test(NAME vellum.web.${name}
        COMMAND ${CMAKE_CROSSCOMPILING_EMULATOR} $<TARGET_FILE:vellum-web-${name}-test>)
endfunction()

# Built with the tests so that it keeps building, but run by hand:
# raster_benchmark.py compares two builds.
vellum_add_web_editor(vellum-web-raster-benchmark
    SOURCES raster_benchmark.cpp EXPORTED_FUNCTIONS raster_frame)
set_target_properties(vellum-web-raster-benchmark PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/raster")

vellum_add_web_view_test(page-services)
vellum_add_web_view_test(input-router)

vellum_add_web_view_test(view-tree)
target_include_directories(vellum-web-view-tree-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/canvas/src")
# Every object of the library, with nothing discarded: a consumer's editor may
# use any widget, and wasm-ld only reports a missing symbol something reaches.
target_link_options(vellum-web-view-tree-test PRIVATE
    "-Wl,--no-gc-sections"
    "-Wl,--whole-archive" "$<TARGET_FILE:vellum-web-view>" "-Wl,--no-whole-archive")

add_custom_target(vellum-web-view-tests DEPENDS
    vellum-web-raster-benchmark
    vellum-web-page-services-test
    vellum-web-input-router-test
    vellum-web-view-tree-test
)
