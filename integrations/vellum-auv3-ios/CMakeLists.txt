# Export the AU controller and its container with the installed view host.
add_library(vellum-ios-auv3 STATIC
    ios_au_editor_controller.mm
    "${PROJECT_SOURCE_DIR}/framework/core/view/platform/ios/ios_au_editor_controller.mm")
add_library(Vellum::IOSAUv3 ALIAS vellum-ios-auv3)
vellum_runtime_source_checked(vellum-ios-auv3)
set_target_properties(vellum-ios-auv3 PROPERTIES
    EXPORT_NAME IOSAUv3
    OBJCXX_STANDARD 20 OBJCXX_STANDARD_REQUIRED ON)
target_compile_options(vellum-ios-auv3 PRIVATE
    -fno-objc-arc -fapplication-extension -Werror=protocol -Werror=objc-method-access)
target_include_directories(vellum-ios-auv3 PUBLIC
    "$<BUILD_INTERFACE:${PROJECT_SOURCE_DIR}>"
    "$<BUILD_INTERFACE:${PROJECT_SOURCE_DIR}/framework/core/view/include>"
    "$<INSTALL_INTERFACE:${VELLUM_MIRROR_INSTALL_DIR}/include>")
target_link_libraries(vellum-ios-auv3 PUBLIC Vellum::MirrorView_core
    "-framework CoreAudioKit" "-framework AudioToolbox" "-framework UIKit")
# An extension names its controller class in Info.plist, which the linker does
# not read, so the class's object is loaded by its anchor.
target_link_options(vellum-ios-auv3 INTERFACE "LINKER:-u,_vellum_ios_auv3_anchor")
install(TARGETS vellum-ios-auv3 EXPORT VellumMirrorTargets
    ARCHIVE DESTINATION "${VELLUM_MIRROR_INSTALL_DIR}/lib")
install(FILES ios_au_editor_controller.h
    DESTINATION "${VELLUM_MIRROR_INSTALL_DIR}/include/integrations/vellum-auv3-ios")
