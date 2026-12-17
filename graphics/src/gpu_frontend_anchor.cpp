// Vellum::Gpu is kept as a stable forwarding target. The provider group owns
// every GPU implementation object and the pinned Skia/Dawn definitions.
namespace vellum::graphics {
// A Windows DLL exports nothing by default, and this frontend defines no other
// symbol: exporting the anchor gives it the import library its consumers link.
#if defined(_WIN32)
__declspec(dllexport)
#endif
void gpu_frontend_anchor() noexcept {}
}  // namespace vellum::graphics
