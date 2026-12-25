# Two apps outside Pulp's tree, built against a released SDK.
cmake_minimum_required(VERSION 3.24)
project(ReleasedConsumer VERSION 1.0.0 LANGUAGES C CXX)
find_package(Pulp CONFIG REQUIRED)
# Brings its own editor as a UI package.
add_library(released-ui STATIC ui.cpp)
target_link_libraries(released-ui PUBLIC Pulp::format-core)
target_include_directories(released-ui PUBLIC ${CMAKE_CURRENT_SOURCE_DIR})
set_target_properties(released-ui PROPERTIES POSITION_INDEPENDENT_CODE ON
    PULP_EDITOR_FACTORY_FUNCTION "released::editor_factory"
    PULP_EDITOR_FACTORY_HEADER "ui.hpp")
pulp_add_plugin(PackageApp UI released-ui FORMATS Standalone
    PLUGIN_NAME "Package App" BUNDLE_ID "dev.pulp.test.package-app"
    MANUFACTURER "Pulp" VERSION "1.0.0" CATEGORY Effect
    PLUGIN_CODE "PkAp" MANUFACTURER_CODE "PlTs")
target_compile_definitions(PackageApp_Standalone PRIVATE CONSUMER_NAME="Pulp Package App")
# Names no editor, so it gets Pulp's own.
pulp_add_plugin(OwnApp FORMATS Standalone
    PLUGIN_NAME "Own App" BUNDLE_ID "dev.pulp.test.own-app"
    MANUFACTURER "Pulp" VERSION "1.0.0" CATEGORY Effect
    PLUGIN_CODE "OwAp" MANUFACTURER_CODE "PlTs")
target_compile_definitions(OwnApp_Standalone PRIVATE CONSUMER_NAME="Pulp Own App")
