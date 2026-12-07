// The macOS plug-in view host renders offscreen when asked: no presentable
// surface for its Metal layer, and frame capture still works. The default host
// keeps presenting to its layer. No window is involved.

// timing-stress-exempt: the run loop wait is only a bounded deadline for a present; no check depends on how long anything took.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/runtime/trace.hpp>
#include <vellum/runtime/trace_session.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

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

// A host may size the editor before it parents it (CLAP and AU set the size
// first). That resize only lays out: it presents nothing and marks nothing. A
// frame presented before the view has a parent (present_first_frame() on an
// unparented host) is composited nowhere, so it is not the editor's first
// present either; the first frame painted inside a parent is.
FRAMEWORK_TEST(a_resize_before_the_editor_is_parented_does_not_mark_first_present) {
    View root;
    auto host = make_host(root, false);
    CHECK(host != nullptr);
    if (!host || host->gpu_surface() == nullptr) {
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        return;
    }
    const auto resized = trace_bytes_around([&] { host->set_size(300, 150); });
    CHECK(host->presented_frame_count() == 0);
    const auto unparented = trace_bytes_around([&] { CHECK(host->present_first_frame()); });
    // Control: a frame did reach output before the parent, so the mark below
    // is not absent merely because nothing was presented.
    CHECK(host->presented_frame_count() == 1);
    if (!resized || !unparented)
        return; // compiled out: nothing to read
    CHECK(resized->find("editor_first_present") == std::string::npos);
    CHECK(unparented->find("editor_first_present") == std::string::npos);

    // A window that is never ordered in: the view is in a window, so its
    // attach frame is painted, and nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 300, 150)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    const auto attached = trace_bytes_around([&] {
        CHECK(host->try_attach_to_parent((__bridge void*)window.contentView));
    });
    CHECK(attached.has_value());
    if (!attached)
        return;
    const auto count = [](const std::string& bytes) {
        std::size_t n = 0;
        for (auto at = bytes.find("editor_first_present"); at != std::string::npos;
             at = bytes.find("editor_first_present", at + 1))
            ++n;
        return n;
    };
    CHECK(count(*attached) == 1);
    // A later presented frame is not a first present.
    const auto frames = host->presented_frame_count();
    const auto later = trace_bytes_around([&] { CHECK(host->present_first_frame()); });
    CHECK(host->presented_frame_count() > frames); // control: a frame was presented
    CHECK(later && count(*later) == 0);
    host->detach();
    [window close];
}

// The width and height a PNG's IHDR chunk records.
std::optional<std::pair<uint32_t, uint32_t>> png_size(const std::vector<uint8_t>& png) {
    if (png.size() < 24) return std::nullopt;
    const auto be32 = [&](std::size_t at) {
        return (uint32_t(png[at]) << 24) | (uint32_t(png[at + 1]) << 16) |
               (uint32_t(png[at + 2]) << 8) | uint32_t(png[at + 3]);
    };
    return std::make_pair(be32(16), be32(20));
}

// A capture taken after set_size() on an editor that has no parent yet is at
// the new size: the pending resize is applied before the capture, and nothing
// is presented.
FRAMEWORK_TEST(a_capture_after_a_resize_before_parenting_is_at_the_new_size) {
    View root;
    auto host = make_host(root, false);
    CHECK(host != nullptr);
    if (!host || host->gpu_surface() == nullptr) {
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        return;
    }
    NSView* view = (__bridge NSView*)host->native_handle();
    const CGFloat scale = view.layer.contentsScale;
    const auto before = png_size(host->capture_back_buffer_png());
    CHECK(before && before->first == uint32_t(200 * scale)); // control: the initial size
    host->set_size(300, 150);
    const auto after = png_size(host->capture_back_buffer_png());
    std::printf("capture before resize %ux%u, after %ux%u (scale %.0f)\n",
                before ? before->first : 0, before ? before->second : 0,
                after ? after->first : 0, after ? after->second : 0, scale);
    CHECK(after && after->first == uint32_t(300 * scale) && after->second == uint32_t(150 * scale));
    CHECK(host->presented_frame_count() == 0);
}

// An offscreen editor attached to a container that is in no window still paints
// a queued repaint: its output is its own surface, not a window.
FRAMEWORK_TEST(an_offscreen_editor_in_a_windowless_container_paints_a_queued_repaint) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    auto host = make_host(root, true);
    CHECK(host != nullptr);
    if (!host || host->gpu_surface() == nullptr) {
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        return;
    }
    NSView* container = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 200, 100)];
    host->attach_to_parent((__bridge void*)container);
    const auto frames = host->presented_frame_count();
    host->repaint();
    NSDate* deadline = [NSDate dateWithTimeIntervalSinceNow:2.0];
    while (host->presented_frame_count() == frames && [deadline timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    std::printf("offscreen in a windowless container: %zu frame(s) before the repaint, %zu after\n",
                frames, host->presented_frame_count());
    CHECK(host->presented_frame_count() > frames);
    host->detach();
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
