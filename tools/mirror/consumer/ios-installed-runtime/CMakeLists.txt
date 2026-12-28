cmake_minimum_required(VERSION 3.24)
project(VellumInstalledIOSRuntime LANGUAGES CXX OBJC OBJCXX)
if(NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    message(FATAL_ERROR "The iOS runtime test requires iOS")
endif()
if(NOT IS_DIRECTORY "${VELLUM_SDK_PREFIX}")
    message(FATAL_ERROR "VELLUM_SDK_PREFIX must name an extracted SDK")
endif()
set(CMAKE_FIND_USE_PACKAGE_REGISTRY FALSE)
set(CMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY FALSE)
find_package(Vellum CONFIG REQUIRED PATHS "${VELLUM_SDK_PREFIX}/lib/cmake/Vellum"
    NO_DEFAULT_PATH NO_CMAKE_FIND_ROOT_PATH)

set(identifier org.vellum.installed-ios-runtime)
add_executable(vellum-runtime-app MACOSX_BUNDLE app.mm)
target_compile_options(vellum-runtime-app PRIVATE -fno-objc-arc)
target_link_libraries(vellum-runtime-app PRIVATE
    Vellum::MirrorView_core Vellum::Gpu Vellum::DawnHeaders)
set_target_properties(vellum-runtime-app PROPERTIES
    OBJCXX_STANDARD 20 OBJCXX_STANDARD_REQUIRED ON
    MACOSX_BUNDLE_INFO_PLIST "${CMAKE_CURRENT_SOURCE_DIR}/Info.plist.in"
    XCODE_ATTRIBUTE_TARGETED_DEVICE_FAMILY "1,2"
    XCODE_ATTRIBUTE_PRODUCT_BUNDLE_IDENTIFIER "${identifier}")

# Xcode builds a runner app around a bundle of this product type.
add_library(vellum-runtime-tests MODULE ui_tests.m)
target_link_libraries(vellum-runtime-tests PRIVATE "-framework XCTest" "-framework UIKit"
    "-framework CoreGraphics" "-framework Foundation")
set_target_properties(vellum-runtime-tests PROPERTIES
    BUNDLE TRUE BUNDLE_EXTENSION xctest
    XCODE_PRODUCT_TYPE com.apple.product-type.bundle.ui-testing
    XCODE_ATTRIBUTE_CLANG_ENABLE_OBJC_ARC YES
    XCODE_ATTRIBUTE_GENERATE_INFOPLIST_FILE YES
    XCODE_ATTRIBUTE_TARGETED_DEVICE_FAMILY "1,2"
    XCODE_ATTRIBUTE_TEST_TARGET_NAME vellum-runtime-app
    XCODE_ATTRIBUTE_PRODUCT_BUNDLE_IDENTIFIER "${identifier}.tests")
add_dependencies(vellum-runtime-tests vellum-runtime-app)
