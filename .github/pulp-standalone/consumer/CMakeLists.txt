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
# The Audio/MIDI settings form, announced as a UI package announces one.
set_property(GLOBAL APPEND PROPERTY PULP_STANDALONE_PANEL_PROVIDERS
    "consumer-ui|consumer_ui.hpp|consumer::install_form")
pulp_add_plugin(ConsumerApp UI consumer-ui FORMATS Standalone
    PLUGIN_NAME "Consumer App" BUNDLE_ID "dev.pulp.test.consumer-app"
    MANUFACTURER "Pulp" VERSION "1.0.0" CATEGORY Effect
    PLUGIN_CODE "CnAp" MANUFACTURER_CODE "PlTs")
target_compile_definitions(ConsumerApp_Standalone PRIVATE CONSUMER_NAME="Pulp Consumer App")
if(CONSUMER_MODE STREQUAL "vellum")
    # Names no editor, so the SDK gives it the default one, drawn by Vellum.
    pulp_add_plugin(VellumApp FORMATS Standalone
        PLUGIN_NAME "Vellum App" BUNDLE_ID "dev.pulp.test.vellum-app"
        MANUFACTURER "Pulp" VERSION "1.0.0" CATEGORY Effect
        PLUGIN_CODE "VlAp" MANUFACTURER_CODE "PlTs")
    target_compile_definitions(VellumApp_Standalone PRIVATE CONSUMER_NAME="Pulp Vellum App")
    # A Vellum editor with a text field.
    pulp_add_vellum_editor_package(text-ui VIEW_HEADER text_view.hpp VIEW_TYPE consumer::TextView
        VIEW_INCLUDE_DIRS ${CMAKE_CURRENT_SOURCE_DIR})
    pulp_add_plugin(TextApp UI text-ui FORMATS Standalone
        PLUGIN_NAME "Text App" BUNDLE_ID "dev.pulp.test.text-app"
        MANUFACTURER "Pulp" VERSION "1.0.0" CATEGORY Effect
        PLUGIN_CODE "TxAp" MANUFACTURER_CODE "PlTs")
    target_compile_definitions(TextApp_Standalone PRIVATE CONSUMER_NAME="Pulp Text App")
endif()
