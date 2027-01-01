#include "../src/dawn_device_status.hpp"
#include <vellum/rmlui/dawn_headless.hpp>
int main() {
    gpu_runtime::GpuSurface::Config config;
    config.backend_preference = gpu_runtime::GpuSurface::AdapterBackendPreference::null_backend;
    auto runtime = gpu_runtime::GpuSurface::create_dawn();
    if (!runtime->initialize(config)) return 1;
    if (vellum::rmlui::dawn_detail::device_lost(*runtime)) return 1;
    auto device = *static_cast<wgpu::Device*>(runtime->dawn_device_handle());
    device.Destroy();
    if (!vellum::rmlui::dawn_detail::device_lost(*runtime)) return 1;
    vellum::rmlui::DawnHeadless headless(config);
    headless.begin_frame();
    headless.renderer().PushLayer();
    try { headless.end_frame(); return 1; }
    catch (const std::runtime_error&) { headless.abandon_frame(); }
    headless.begin_frame();
    headless.end_frame();
    try { headless.readback(); }
    catch (const std::runtime_error&) { return 0; }
    return 1;
}
