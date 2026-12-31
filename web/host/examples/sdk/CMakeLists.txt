cmake_minimum_required(VERSION 3.24)
project(VellumWebSdkExample LANGUAGES CXX)

find_package(VellumWebView CONFIG REQUIRED PATHS "${VellumWebView_ROOT}"
    NO_DEFAULT_PATH NO_CMAKE_FIND_ROOT_PATH)
vellum_add_web_editor(editor SOURCES editor.cpp
    EXPORTED_FUNCTIONS open_editor painted capture_size)
configure_file(index.html index.html COPYONLY)
