# A plug-in project outside Pulp's tree, built against an installed SDK only.
cmake_minimum_required(VERSION 3.24)
project(StandaloneConsumer VERSION 1.0.0 LANGUAGES C CXX)
find_package(Pulp CONFIG REQUIRED)
add_library(consumer-ui STATIC consumer_ui.cpp)
target_link_libraries(consumer-ui PUBLIC Pulp::format-core PRIVATE SDL3::Headers)
target_include_directories(consumer-ui PUBLIC ${CMAKE_CURRENT_SOURCE_DIR})
set_target_properties(consumer-ui PROPERTIES POSITION_INDEPENDENT_CODE ON
    PULP_EDITOR_FACTORY_FUNCTION "consumer::editor_factory"
    PULP_EDITOR_FACTORY_HEADER "consumer_ui.hpp")
pulp_add_plugin(ConsumerApp UI consumer-ui FORMATS Standalone
    PLUGIN_NAME "Consumer App" BUNDLE_ID "dev.pulp.test.consumer-app"
    MANUFACTURER "Pulp" VERSION "1.0.0" CATEGORY Effect
    PLUGIN_CODE "CnAp" MANUFACTURER_CODE "PlTs")
