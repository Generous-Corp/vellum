# Tests of the browser view library. Those from vellum_add_web_view_test run in
# Node; those that run run_browser_test.py need a browser with WebGL2.

function(vellum_add_web_view_test name)
    string(REPLACE "-" "_" _source "${name}")
    add_executable(vellum-web-${name}-test ${_source}_test.cpp)
    target_link_libraries(vellum-web-${name}-test PRIVATE vellum-web-view)
    target_link_options(vellum-web-${name}-test PRIVATE
        "-sENVIRONMENT=node" "-sALLOW_MEMORY_GROWTH=1" "-sEXIT_RUNTIME=1" "-sASSERTIONS=1")
    add_test(NAME vellum.web.${name}
        COMMAND ${CMAKE_CROSSCOMPILING_EMULATOR} $<TARGET_FILE:vellum-web-${name}-test>)
endfunction()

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

# Links a module that a page loads, into the folder the page is served from.
function(vellum_web_page_module target directory page)
    target_link_libraries(${target} PRIVATE vellum-web-view)
    target_link_options(${target} PRIVATE
        "-sENVIRONMENT=web" "-sMODULARIZE=1" "-sEXPORT_ES6=1" "-sALLOW_MEMORY_GROWTH=1"
        "-sASSERTIONS=1" "-sEXPORTED_RUNTIME_METHODS=ccall" "--no-entry")
    set_target_properties(${target} PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${directory}")
    configure_file(${page} "${directory}/index.html" COPYONLY)
endfunction()

find_package(Python3 3.9 REQUIRED COMPONENTS Interpreter)

add_executable(vellum-web-skia-surface-test skia_surface_test.cpp)
vellum_web_page_module(vellum-web-skia-surface-test
    "${CMAKE_CURRENT_BINARY_DIR}/skia-surface" skia_surface_test.html)
target_include_directories(vellum-web-skia-surface-test PRIVATE
    "${PROJECT_SOURCE_DIR}/framework/core/render/src")
add_test(NAME vellum.web.skia-surface
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/run_browser_test.py"
        --root "${CMAKE_CURRENT_BINARY_DIR}/skia-surface" --page index.html)

# Pages driven through DevTools, with input they cannot make for themselves.
add_executable(vellum-web-input-web-test input_web_test.cpp)
vellum_web_page_module(vellum-web-input-web-test
    "${CMAKE_CURRENT_BINARY_DIR}/input-web" input_web_test.html)
add_test(NAME vellum.web.input-web
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/input_web_test.py"
        "${CMAKE_CURRENT_BINARY_DIR}/input-web")
# Built as a consumer builds an editor, and served from a folder below its page.
set(_vellum_web_asset "${CMAKE_CURRENT_BINARY_DIR}/@assets/window@host.html")
configure_file(window_host_test.html "${_vellum_web_asset}" COPYONLY)
vellum_add_web_editor(vellum-web-window-host-test SOURCES window_host_test.cpp
    EXPORTED_FUNCTIONS host_asset_bytes ASSETS "${_vellum_web_asset}")
target_link_options(vellum-web-window-host-test PRIVATE "-sASSERTIONS=1")
set_target_properties(vellum-web-window-host-test PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/window-host/editor")
# The same editor served from a second folder, as another one would be.
foreach(_file IN ITEMS js wasm data)
    add_custom_command(TARGET vellum-web-window-host-test POST_BUILD COMMAND "${CMAKE_COMMAND}" -E copy
        "${CMAKE_CURRENT_BINARY_DIR}/window-host/editor/vellum-web-window-host-test.${_file}"
        "${CMAKE_CURRENT_BINARY_DIR}/window-host/other/vellum-web-window-host-test.${_file}")
endforeach()
configure_file(window_host_test.html "${CMAKE_CURRENT_BINARY_DIR}/window-host/index.html" COPYONLY)
add_test(NAME vellum.web.window-host
    COMMAND "${Python3_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/window_host_test.py"
        "${CMAKE_CURRENT_BINARY_DIR}/window-host")
set_tests_properties(vellum.web.input-web vellum.web.window-host PROPERTIES SKIP_RETURN_CODE 77)

add_custom_target(vellum-web-view-tests DEPENDS
    vellum-web-page-services-test
    vellum-web-input-router-test
    vellum-web-view-tree-test
    vellum-web-skia-surface-test
    vellum-web-input-web-test
    vellum-web-window-host-test
)
