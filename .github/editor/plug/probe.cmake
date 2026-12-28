set(PULP_PLUGIN_ENTRY_DIR "${CMAKE_SOURCE_DIR}/examples/pulp-gain")
pulp_add_plugin(OpenProbe UI_ENGINE vellum UI_SCRIPT "${CMAKE_CURRENT_LIST_DIR}/main.js" FORMATS CLAP VST3
    PLUGIN_NAME "OpenProbe" BUNDLE_ID "invalid.example.openprobe" MANUFACTURER "Trial" VERSION "1.0.0" CATEGORY Effect
    PLUGIN_CODE "OpPr" MANUFACTURER_CODE "Tria")
target_include_directories(OpenProbe_Core INTERFACE "${CMAKE_SOURCE_DIR}/examples/pulp-gain")
