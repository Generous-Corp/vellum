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

// Without a design viewport the editor sizes the root itself; a child added
// after the first frame (a document's requestAnimationFrame or a React commit)
// must still be laid out before the next frame paints it.
FRAMEWORK_TEST(a_child_added_after_the_first_frame_is_laid_out_without_a_design_viewport) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    root.flex().direction = FlexDirection::column;
    auto host = make_host(root, true);
    CHECK(host != nullptr);
    if (!host || host->gpu_surface() == nullptr) {
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        return;
    }
    auto add_row = [&root] {
        auto row = std::make_unique<View>();
        row->flex().preferred_height = 20;
        View* raw = row.get();
        CHECK(root.add_child(std::move(row)) == nullptr);
        return raw;
    };
    View* first = add_row();
    root.layout_children_if_needed();
    CHECK(host->present_first_frame());
    View* second = add_row();
    CHECK(second->bounds().height == 0.0f); // control: nothing has laid it out yet
    CHECK(host->present_first_frame());
    CHECK(first->bounds().y == 0.0f);
    CHECK(second->bounds().y == 20.0f);
    CHECK(second->bounds().height == 20.0f);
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
