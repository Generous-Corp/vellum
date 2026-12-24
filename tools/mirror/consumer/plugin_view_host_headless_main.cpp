// An installed consumer of the plug-in editor host, built without
// VELLUM_MIRROR_BUILD, for platforms where plugin_view_host_main.mm does not
// build. The host subclasses PluginViewHost, so the run links and calls the
// installed destructor, observe_gpu_surface() and publish_gpu_surface(), the
// members whose signatures carry the GpuSurface pointer.

#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/view/plugin_view_host.hpp>

#include <cstdio>
#include <string>
#include <vector>

namespace {

using Host = vellum::view::PluginViewHost;

class StubHost final : public Host {
public:
    StubHost() { mark_gpu_surface_pending(); }
    vellum::view::NativeViewHandle native_handle() override { return nullptr; }
    void attach_to_parent(vellum::view::NativeViewHandle) override {}
    void detach() override {}
    void repaint() override {}
    void set_size(uint32_t width, uint32_t height) override { size_ = {width, height}; }
    Size get_size() const override { return size_; }
    void give_up_on_gpu() { publish_gpu_surface(nullptr, GpuSurfaceState::unavailable); }

private:
    Size size_{};
};

int fail(const char* what) {
    std::fprintf(stderr, "plugin view host consumer: %s\n", what);
    return 1;
}

}  // namespace

int main() {
    std::string error;
    if (!vellum::app_host::register_native_dawn_bootstrap(&error))
        return fail(error.c_str());
    std::vector<Host::GpuSurfaceState> seen;
    {
        StubHost host;
        const auto subscription = host.observe_gpu_surface(
            [&seen](const Host::GpuSurfaceStatus& status) { seen.push_back(status.state); });
        host.give_up_on_gpu();
        if (host.gpu_surface_state() != Host::GpuSurfaceState::unavailable)
            return fail("publish_gpu_surface did not record unavailable");
        if (!subscription) return fail("the subscription is inactive while the host lives");
    }
    if (seen != std::vector<Host::GpuSurfaceState>{Host::GpuSurfaceState::pending,
                                                   Host::GpuSurfaceState::unavailable})
        return fail("observers did not see pending then unavailable");
    std::puts("plugin view host consumer: ok");
    return 0;
}
