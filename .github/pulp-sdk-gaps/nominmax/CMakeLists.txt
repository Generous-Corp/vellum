cmake_minimum_required(VERSION 3.24)
project(Gain VERSION 1.0.0 LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 20)
add_compile_options(/we4005) # a redefined macro is an error
find_package(Pulp REQUIRED)
set(PULP_PLUGIN_ENTRY_DIR "${CMAKE_CURRENT_SOURCE_DIR}/src")
pulp_add_plugin(Gain NO_EDITOR SOURCES src/gain.cpp FORMATS CLAP PLUGIN_NAME "Gain" BUNDLE_ID com.acme.gain MANUFACTURER Acme VERSION 1.0.0)
