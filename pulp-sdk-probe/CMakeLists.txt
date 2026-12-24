cmake_minimum_required(VERSION 3.24)
project(PulpSdkExceptions LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Pulp CONFIG REQUIRED)

# The plug-in's own library, once with the default flags and once without
# inlining, where the throw calls whichever constructor the linker kept.
add_library(own STATIC throw.cpp)
target_compile_definitions(own PRIVATE NAME=own)
add_library(own_calls STATIC throw.cpp)
target_compile_definitions(own_calls PRIVATE NAME=own_calls)
target_compile_options(own_calls PRIVATE /Ob0)

if(NOT MODE STREQUAL "natural")
    # A dependency of skia::skia follows its archives.
    set_property(TARGET skia::skia APPEND PROPERTY INTERFACE_LINK_LIBRARIES own own_calls)
endif()
if(MODE STREQUAL "fixed")
    add_library(std_exceptions OBJECT ../gpu-runtime/src/windows_std_exceptions.cpp)
    target_compile_options(std_exceptions PRIVATE /EHsc /Ob0)
    set_property(TARGET skia::skia APPEND PROPERTY
        INTERFACE_LINK_LIBRARIES "$<TARGET_OBJECTS:std_exceptions>")
endif()

add_executable(app app.cpp check.cpp)
target_link_libraries(app PRIVATE Pulp::render)
if(MODE STREQUAL "natural")
    target_link_libraries(app PRIVATE own own_calls)
endif()
target_link_options(app PRIVATE "LINKER:/MAP:${CMAKE_BINARY_DIR}/app.map")

# A plug-in made the documented way, whose processor uses its own library.
pulp_add_plugin(Probe SOURCES processor.cpp check.cpp FORMATS CLAP
    PLUGIN_NAME "Probe" BUNDLE_ID "com.example.probe" MANUFACTURER "Example"
    VERSION "1.0.0" CATEGORY Effect PLUGIN_CODE "Prob" MANUFACTURER_CODE "Exam")
if(MODE STREQUAL "natural")
    target_link_libraries(Probe_Core PUBLIC own own_calls)
endif()
target_link_options(Probe_CLAP PRIVATE "LINKER:/MAP:${CMAKE_BINARY_DIR}/plugin.map")
add_executable(load load.cpp)
