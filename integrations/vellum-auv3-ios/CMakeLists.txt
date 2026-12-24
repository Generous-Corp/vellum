# The AU controller. Its container view is part of view-core, in the provider.
add_library(vellum-ios-auv3 STATIC ios_au_editor_controller.mm)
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
    "$<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>")
target_link_libraries(vellum-ios-auv3 PUBLIC Vellum::MirrorView_core
    "-framework CoreAudioKit" "-framework AudioToolbox" "-framework UIKit")
# An extension names its controller class in Info.plist, which the linker does
# not read, so the class's object is loaded by its anchor.
target_link_options(vellum-ios-auv3 INTERFACE "LINKER:-u,_vellum_ios_auv3_anchor")
# Outside the mirror subtree, which carries no audio framework use. The package
# loads this export after the mirror's, whose view target it links.
install(TARGETS vellum-ios-auv3 EXPORT VellumIOSAUv3Targets
    ARCHIVE DESTINATION "${CMAKE_INSTALL_LIBDIR}")
install(EXPORT VellumIOSAUv3Targets
    NAMESPACE Vellum::
    DESTINATION "${CMAKE_INSTALL_LIBDIR}/cmake/Vellum")
install(FILES ios_au_editor_controller.h
    DESTINATION "${CMAKE_INSTALL_INCLUDEDIR}/integrations/vellum-auv3-ios")
