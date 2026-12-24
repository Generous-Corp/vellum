cmake_minimum_required(VERSION 3.24)
project(VellumInstalledIOSConsumer LANGUAGES CXX OBJCXX)
if(NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    message(FATAL_ERROR "The installed AUv3 consumer requires iOS")
endif()
if(NOT IS_DIRECTORY "${VELLUM_SDK_PREFIX}")
    message(FATAL_ERROR "VELLUM_SDK_PREFIX must name an extracted SDK")
endif()
set(CMAKE_FIND_USE_PACKAGE_REGISTRY FALSE)
set(CMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY FALSE)
find_package(Vellum CONFIG REQUIRED PATHS "${VELLUM_SDK_PREFIX}/lib/cmake/Vellum"
    NO_DEFAULT_PATH)
file(REAL_PATH "${VELLUM_SDK_PREFIX}" _prefix)
file(REAL_PATH "${Vellum_DIR}" _package)
cmake_path(IS_PREFIX _prefix "${_package}" NORMALIZE _inside)
if(NOT _inside)
    message(FATAL_ERROR "Vellum resolved outside the installed prefix")
endif()
if(NOT TARGET Vellum::IOSAUv3)
    message(FATAL_ERROR "The SDK does not export Vellum::IOSAUv3")
endif()
add_executable(vellum-installed-ios-auv3 ios_au_editor_controller_test.mm)
set_target_properties(vellum-installed-ios-auv3 PROPERTIES
    OBJCXX_STANDARD 20 OBJCXX_STANDARD_REQUIRED ON
    BUILD_WITH_INSTALL_RPATH TRUE
    INSTALL_RPATH "@executable_path/sdk/lib;@executable_path/sdk/mirror/lib"
    MACOSX_BUNDLE TRUE
    MACOSX_BUNDLE_GUI_IDENTIFIER "org.vellum.installed-ios-auv3"
    MACOSX_BUNDLE_BUNDLE_NAME "vellum-installed-ios-auv3"
    MACOSX_BUNDLE_BUNDLE_VERSION "1"
    MACOSX_BUNDLE_SHORT_VERSION_STRING "1.0")
target_compile_options(vellum-installed-ios-auv3 PRIVATE -fno-objc-arc)
target_link_libraries(vellum-installed-ios-auv3 PRIVATE Vellum::IOSAUv3)
