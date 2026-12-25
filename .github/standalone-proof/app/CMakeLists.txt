# An app outside Pulp's tree, built against an installed Pulp SDK only.
cmake_minimum_required(VERSION 3.24)
project(CursorApp VERSION 1.0.0 LANGUAGES C CXX)
find_package(Pulp CONFIG REQUIRED)
pulp_add_plugin(CursorApp FORMATS Standalone
    PLUGIN_NAME "Cursor App" BUNDLE_ID "dev.pulp.test.cursor-app"
    MANUFACTURER "Pulp" VERSION "1.0.0" CATEGORY Effect
    PLUGIN_CODE "CuAp" MANUFACTURER_CODE "PlTs")
