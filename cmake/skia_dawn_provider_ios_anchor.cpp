// Xcode archives a target only when it compiles a source, and the iOS provider's
// code is one prelinked object (VellumIosStaticProvider.cmake).
extern "C" void vellum_skia_dawn_provider_archive_anchor() {}
