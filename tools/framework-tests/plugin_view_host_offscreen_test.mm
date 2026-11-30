// The macOS plug-in view host renders offscreen when asked: no presentable
// surface for its Metal layer, and frame capture still works. The default host
// keeps presenting to its layer. No window is involved.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <memory>
#include <string>

namespace {

using namespace vellum::view;

std::unique_ptr<PluginViewHost> make_host(View& root, bool offscreen) {
    PluginViewHost::Options options;
    options.size = {200, 100};
    options.use_gpu = true;
    options.offscreen = offscreen;
    return PluginViewHost::create(root, options);
}

FRAMEWORK_TEST(an_offscreen_host_creates_no_presentable_surface) {
    View root;
    auto host = make_host(root, true);
    CHECK(host != nullptr);
    if (!host || host->gpu_surface() == nullptr) {
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        return;
    }
    CHECK(host->is_gpu_backed());
    CHECK(!host->gpu_surface()->has_surface());
    CHECK(host->native_handle() != nullptr);
    // The offscreen target is the output: a frame still reaches capture.
    CHECK(host->present_first_frame());
    CHECK(!host->capture_back_buffer_png().empty());
}

FRAMEWORK_TEST(a_default_host_presents_to_its_metal_layer) {
    View root;
    auto host = make_host(root, false);
    CHECK(host != nullptr);
    if (!host || host->gpu_surface() == nullptr) {
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        return;
    }
    CHECK(host->gpu_surface()->has_surface());
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        return framework_test::run_all();
    }
}
