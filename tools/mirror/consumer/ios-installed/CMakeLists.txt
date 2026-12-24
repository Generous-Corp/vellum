cmake_minimum_required(VERSION 3.24)
project(VellumInstalledIOSConsumer LANGUAGES CXX OBJCXX)
if(NOT CMAKE_SYSTEM_NAME STREQUAL "iOS")
    message(FATAL_ERROR "The installed iOS consumers require iOS")
endif()
if(NOT IS_DIRECTORY "${VELLUM_SDK_PREFIX}")
    message(FATAL_ERROR "VELLUM_SDK_PREFIX must name an extracted SDK")
endif()
set(CMAKE_FIND_USE_PACKAGE_REGISTRY FALSE)
set(CMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY FALSE)
# CMake searches only the iOS SDK for packages unless told otherwise.
find_package(Vellum CONFIG REQUIRED PATHS "${VELLUM_SDK_PREFIX}/lib/cmake/Vellum"
    NO_DEFAULT_PATH NO_CMAKE_FIND_ROOT_PATH)
file(REAL_PATH "${VELLUM_SDK_PREFIX}" _prefix)
file(REAL_PATH "${Vellum_DIR}" _package)
cmake_path(IS_PREFIX _prefix "${_package}" NORMALIZE _inside)
if(NOT _inside)
    message(FATAL_ERROR "Vellum resolved outside the installed prefix")
endif()
if(NOT TARGET Vellum::IOSAUv3)
    message(FATAL_ERROR "The SDK does not export Vellum::IOSAUv3")
endif()

# Every consumer links the SDK's archives; nothing is copied into a bundle.
function(vellum_ios_consumer name)
    add_executable("${name}" ${ARGN})
    set_target_properties("${name}" PROPERTIES
        OBJCXX_STANDARD 20 OBJCXX_STANDARD_REQUIRED ON
        CXX_STANDARD 20 CXX_STANDARD_REQUIRED ON
        MACOSX_BUNDLE TRUE
        MACOSX_BUNDLE_GUI_IDENTIFIER "org.vellum.installed-ios.${name}"
        MACOSX_BUNDLE_BUNDLE_NAME "${name}"
        MACOSX_BUNDLE_BUNDLE_VERSION "1"
        MACOSX_BUNDLE_SHORT_VERSION_STRING "1.0")
    target_compile_options("${name}" PRIVATE -fno-objc-arc)
endfunction()

# The controller test, which drives the AUv3 editor from a plain app.
vellum_ios_consumer(vellum-installed-ios-auv3 ios_au_editor_controller_test.mm)
target_link_libraries(vellum-installed-ios-auv3 PRIVATE Vellum::IOSAUv3)

# An app that opens a Vellum window and renders text through the GPU library.
vellum_ios_consumer(vellum-installed-ios-app ios_installed_app_test.mm)
target_link_libraries(vellum-installed-ios-app PRIVATE
    Vellum::MirrorView_core Vellum::Gpu Vellum::DawnHeaders)

# The app's AUv3 extension. Its source never names the controller class: only
# Info.plist does, so the class reaches the binary through the SDK's anchor.
vellum_ios_consumer(vellum-installed-ios-extension extension_main.mm)
set_target_properties(vellum-installed-ios-extension PROPERTIES
    XCODE_PRODUCT_TYPE "com.apple.product-type.app-extension"
    BUNDLE_EXTENSION appex
    XCODE_ATTRIBUTE_WRAPPER_EXTENSION appex
    XCODE_ATTRIBUTE_APPLICATION_EXTENSION_API_ONLY YES
    MACOSX_BUNDLE_GUI_IDENTIFIER "org.vellum.installed-ios.vellum-installed-ios-app.extension"
    MACOSX_BUNDLE_INFO_PLIST "${CMAKE_CURRENT_SOURCE_DIR}/ExtensionInfo.plist.in")
target_compile_options(vellum-installed-ios-extension PRIVATE -fapplication-extension)
target_link_options(vellum-installed-ios-extension PRIVATE "LINKER:-e,_NSExtensionMain")
target_link_libraries(vellum-installed-ios-extension PRIVATE Vellum::IOSAUv3)
set_target_properties(vellum-installed-ios-app PROPERTIES
    XCODE_EMBED_APP_EXTENSIONS vellum-installed-ios-extension)
add_dependencies(vellum-installed-ios-app vellum-installed-ios-extension)

# Negative controls: an app that carries another Skia, before and after
# Vellum on the link line. Neither may link.
add_library(other-skia STATIC EXCLUDE_FROM_ALL other_skia.cpp)
foreach(order IN ITEMS first last)
    vellum_ios_consumer(vellum-installed-ios-second-skia-${order} second_skia_main.mm)
    set_target_properties(vellum-installed-ios-second-skia-${order} PROPERTIES EXCLUDE_FROM_ALL TRUE)
endforeach()
target_link_libraries(vellum-installed-ios-second-skia-first PRIVATE other-skia Vellum::Gpu)
target_link_libraries(vellum-installed-ios-second-skia-last PRIVATE Vellum::Gpu other-skia)
