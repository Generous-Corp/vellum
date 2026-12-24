# An editor built from an SDK's web/view/ folder alone, with no Vellum checkout.
#
# emcmake cmake -S <this folder> -B <build> -DVellumWebView_ROOT=<sdk>/web/view
# cmake --build <build>

cmake_minimum_required(VERSION 3.24)
project(VellumWebViewConsumer CXX)
# Not on Emscripten's own search path.
find_package(VellumWebView CONFIG REQUIRED PATHS "${VellumWebView_ROOT}" NO_DEFAULT_PATH NO_CMAKE_FIND_ROOT_PATH)

# Every header in the folder compiles for a consumer.
file(GLOB_RECURSE _headers RELATIVE "${VellumWebView_ROOT}/include"
    "${VellumWebView_ROOT}/include/vellum/*.hpp")
list(LENGTH _headers _count)
if(_count LESS 100)
    message(FATAL_ERROR "Found only ${_count} Vellum headers under ${VellumWebView_ROOT}/include")
endif()
# These two redefine types of geometry.hpp and table.hpp, so no source includes both.
set(_apart vellum/view/resizable_shell.hpp vellum/view/table_model.hpp)
list(REMOVE_ITEM _headers ${_apart})
foreach(_group IN ITEMS _headers _apart)
    list(TRANSFORM ${_group} REPLACE "(.+)" "#include <\\1>\n" OUTPUT_VARIABLE _includes)
    list(JOIN _includes "" _includes)
    file(CONFIGURE OUTPUT include${_group}.cpp CONTENT "@_includes@" @ONLY)
endforeach()

add_executable(editor editor.cpp
    "${CMAKE_CURRENT_BINARY_DIR}/include_headers.cpp" "${CMAKE_CURRENT_BINARY_DIR}/include_apart.cpp")
target_link_libraries(editor PRIVATE Vellum::WebView)
target_link_options(editor PRIVATE
    "-sENVIRONMENT=node" "-sALLOW_MEMORY_GROWTH=1" "-sEXIT_RUNTIME=1" "-sASSERTIONS=1")
# The same sources as a module for a page, which nothing here can run.
vellum_add_web_editor(page SOURCES editor.cpp EXPORTED_FUNCTIONS page_open ASSETS CMakeLists.txt)
# Linking is not enough: a header and library built differently trap when run.
add_custom_command(TARGET editor POST_BUILD
    COMMAND ${CMAKE_CROSSCOMPILING_EMULATOR} "$<TARGET_FILE:editor>" VERBATIM)
