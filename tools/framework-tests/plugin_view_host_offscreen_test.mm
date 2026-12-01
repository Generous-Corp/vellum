// The macOS plug-in view host renders offscreen when asked: no presentable
// surface for its Metal layer, and frame capture still works. The default host
// keeps presenting to its layer. No window is involved.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/runtime/trace.hpp>
#include <vellum/runtime/trace_session.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <optional>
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

// The bytes of a trace recorded around @p run, or nullopt when tracing is
// compiled out (the marks are then no-ops and no session starts).
template <typename Run> std::optional<std::string> trace_bytes_around(Run&& run) {
    const auto path = std::filesystem::temp_directory_path() /
                      ("vellum-first-present-" + std::to_string(std::rand()) + ".pftrace");
    std::filesystem::remove(path);
    const bool started = vellum::runtime::Tracing::start({}, path.string(), 4096u);
    run();
    const auto stopped = vellum::runtime::Tracing::stop();
    if (!vellum::runtime::kTracingEnabled) {
        CHECK(!started);
        return std::nullopt;
    }
    CHECK(started && stopped.ok);
    std::ifstream in(stopped.path, std::ios::binary);
    std::string bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    std::filesystem::remove(path);
    return bytes;
}

// The end of an editor open for a trace comparing editor stacks: the host's
// first presented frame, marked once.
FRAMEWORK_TEST(the_first_presented_frame_marks_editor_first_present_once) {
    View root;
    auto host = make_host(root, true);
    CHECK(host != nullptr);
    if (!host || host->gpu_surface() == nullptr) {
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        return;
    }
    // A capture reads a frame back for a screenshot; it is not a present.
    const auto captured = trace_bytes_around([&] { CHECK(!host->capture_back_buffer_png().empty()); });
    if (!captured)
        return; // compiled out: nothing to read
    CHECK(host->presented_frame_count() == 0);
    CHECK(captured->find("editor_first_present") == std::string::npos);
    const auto first = trace_bytes_around([&] { CHECK(host->present_first_frame()); });
    CHECK(first.has_value());
    if (!first)
        return;
    CHECK(first->find("editor_first_present") != std::string::npos);
    CHECK(host->presented_frame_count() == 1);
    // A later presented frame is not a first present.
    const auto later = trace_bytes_around([&] { CHECK(host->present_first_frame()); });
    CHECK(later.has_value());
    CHECK(host->presented_frame_count() == 2); // control: a frame was presented
    CHECK(later && later->find("editor_first_present") == std::string::npos);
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
