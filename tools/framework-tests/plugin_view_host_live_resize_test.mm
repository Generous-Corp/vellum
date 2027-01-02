// A plug-in editor that the host resizes live (a DAW dragging its editor
// window's edge) gets one size per step through PluginViewHost::set_size, one
// step per main-queue turn. Each step must paint and present the editor once
// at its new size: a second frame for the same step is work the user sees as
// a rough resize and the editor gains nothing from.
//
// The editor attaches into a borderless window that is never ordered in.
// Steps are driven one run-loop turn at a time.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>

namespace {

using namespace vellum::view;

class Counter : public View {
public:
    void paint(vellum::canvas::Canvas&) override { ++paints; }
    int paints = 0;
};

std::unique_ptr<PluginViewHost> make_host(View& root, uint32_t width, uint32_t height) {
    PluginViewHost::Options options;
    options.size = {width, height};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    return PluginViewHost::create(root, options);
}

std::unique_ptr<PluginViewHost> make_cpu_host(View& root) {
    PluginViewHost::Options options;
    options.size = {160, 100};
    options.use_gpu = false;
    return PluginViewHost::create(root, options);
}

NSWindow* hidden_window(CGFloat width, CGFloat height) {
    // Never ordered in: nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, width, height)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    return window;
}

bool has_gpu(PluginViewHost* host) {
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    return host != nullptr && host->gpu_surface() != nullptr;
}

void one_turn() {
    [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                             beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
}

void settle() {
    for (int i = 0; i < 10; ++i) one_turn();
}

struct StepCounts {
    int most_paints = 0;
    int fewest_paints = 1 << 30;
    std::size_t most_presents = 0;
    std::size_t fewest_presents = static_cast<std::size_t>(-1);
    bool every_size_applied = true;
    // Every requested size lies between the start and end sizes.
    bool every_size_in_bounds = true;
    PluginViewHost::Size last{};
};

// Resizes the editor from (w0, h0) to (w1, h1) in `steps` live-resize steps,
// each followed by one run-loop turn, and counts each step's paints and
// presented frames. `editor_layout`, when given, runs before each set_size,
// as an editor that lays its root out for the new size does.
StepCounts live_resize(PluginViewHost& host, Counter& root, uint32_t w0, uint32_t h0, uint32_t w1,
                       uint32_t h1, int steps,
                       const std::function<void(uint32_t, uint32_t)>& editor_layout = {}) {
    StepCounts counts;
    NSView* view = (__bridge NSView*)host.native_handle();
    [view viewWillStartLiveResize];
    for (int i = 1; i <= steps; ++i) {
        // Signed, so a shrink steps down rather than wrapping.
        const auto lerp = [&](uint32_t from, uint32_t to) {
            const double t = static_cast<double>(i) / steps;
            return static_cast<uint32_t>(std::llround(
                static_cast<double>(from) +
                (static_cast<double>(to) - static_cast<double>(from)) * t));
        };
        const uint32_t w = lerp(w0, w1);
        const uint32_t h = lerp(h0, h1);
        counts.every_size_in_bounds = counts.every_size_in_bounds &&
                                      w >= std::min(w0, w1) && w <= std::max(w0, w1) &&
                                      h >= std::min(h0, h1) && h <= std::max(h0, h1);
        const int paints = root.paints;
        const std::size_t presents = host.presented_frame_count();
        if (editor_layout) editor_layout(w, h);
        host.set_size(w, h);
        one_turn();
        const PluginViewHost::Size got = host.get_size();
        counts.every_size_applied = counts.every_size_applied && got.width == w && got.height == h;
        counts.last = got;
        const int step_paints = root.paints - paints;
        const std::size_t step_presents = host.presented_frame_count() - presents;
        counts.most_paints = std::max(counts.most_paints, step_paints);
        counts.fewest_paints = std::min(counts.fewest_paints, step_paints);
        counts.most_presents = std::max(counts.most_presents, step_presents);
        counts.fewest_presents = std::min(counts.fewest_presents, step_presents);
    }
    [view viewDidEndLiveResize];
    return counts;
}

void report(const char* name, const StepCounts& c) {
    std::printf("%s: paints per step %d..%d, presents per step %zu..%zu, sizes %s, %s, "
                "final %ux%u\n",
                name, c.fewest_paints, c.most_paints, c.fewest_presents, c.most_presents,
                c.every_size_applied ? "applied" : "NOT applied",
                c.every_size_in_bounds ? "in bounds" : "OUT OF BOUNDS", c.last.width,
                c.last.height);
}

FRAMEWORK_TEST(a_live_resize_step_paints_and_presents_once) {
    Counter root;
    auto host = make_host(root, 350, 551);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window(700, 1100);
    host->attach_to_parent((__bridge void*)window.contentView);
    settle();

    const StepCounts grow = live_resize(*host, root, 350, 551, 600, 945, 30);
    report("grow", grow);
    settle();
    const StepCounts shrink = live_resize(*host, root, 600, 945, 350, 551, 30);
    report("shrink", shrink);

    // Controls: every step asked for a size between the two ends, took it,
    // and drew it, and each resize ended at its target.
    CHECK(grow.every_size_in_bounds);
    CHECK(shrink.every_size_in_bounds);
    CHECK(grow.every_size_applied);
    CHECK(shrink.every_size_applied);
    CHECK(grow.last.width == 600 && grow.last.height == 945);
    CHECK(shrink.last.width == 350 && shrink.last.height == 551);
    CHECK(grow.fewest_paints >= 1);
    CHECK(shrink.fewest_paints >= 1);
    // One frame per step, painted and presented, no more.
    CHECK(grow.most_paints == 1);
    CHECK(shrink.most_paints == 1);
    CHECK(grow.fewest_presents == 1 && grow.most_presents == 1);
    CHECK(shrink.fewest_presents == 1 && shrink.most_presents == 1);

    settle();
    host->detach();
    host.reset();
    [window close];
}

// An editor resizes its root before handing the size to the host: it sets the
// root's bounds (the new size, or the design size when it scales a design
// viewport) and lays its children out, then calls set_size. Laying out can
// ask for a repaint; that request must not paint a frame of its own at the
// old surface size ahead of the step's frame.
void check_editor_steps(Counter& root, PluginViewHost& host, bool design_viewport) {
    const StepCounts grow = live_resize(host, root, 350, 551, 600, 945, 30,
                                        [&](uint32_t w, uint32_t h) {
                                            root.set_bounds(design_viewport
                                                                ? vellum::view::Rect{0, 0, 350, 551}
                                                                : vellum::view::Rect{0, 0, static_cast<float>(w),
                                                                       static_cast<float>(h)});
                                            root.layout_children();
                                            root.request_repaint();
                                        });
    report(design_viewport ? "editor layout, design viewport" : "editor layout", grow);
    CHECK(grow.every_size_in_bounds);
    CHECK(grow.every_size_applied);
    CHECK(grow.last.width == 600 && grow.last.height == 945);
    CHECK(grow.fewest_paints >= 1);
    CHECK(grow.most_paints == 1);
    CHECK(grow.fewest_presents == 1 && grow.most_presents == 1);
}

FRAMEWORK_TEST(an_editor_that_lays_out_before_each_step_paints_once_per_step) {
    Counter root;
    auto host = make_host(root, 350, 551);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window(700, 1100);
    host->attach_to_parent((__bridge void*)window.contentView);
    settle();
    check_editor_steps(root, *host, false);
    settle();
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_design_viewport_editor_that_lays_out_before_each_step_paints_once_per_step) {
    Counter root;
    auto host = make_host(root, 350, 551);
    if (!has_gpu(host.get())) return;
    host->set_design_viewport(350, 551);
    host->set_fixed_aspect_ratio(350.0f / 551.0f);
    NSWindow* window = hidden_window(700, 1100);
    host->attach_to_parent((__bridge void*)window.contentView);
    settle();
    check_editor_steps(root, *host, true);
    settle();
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_resize_outside_a_live_resize_paints_once) {
    // The same rule for a single programmatic resize (a host restoring the
    // editor's saved size): one frame at the new size.
    Counter root;
    auto host = make_host(root, 350, 551);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window(700, 1100);
    host->attach_to_parent((__bridge void*)window.contentView);
    settle();

    const int paints = root.paints;
    host->set_size(437, 689);
    settle();
    const int painted = root.paints - paints;
    std::printf("one resize: %d paint(s)\n", painted);
    CHECK(host->get_size().width == 437 && host->get_size().height == 689);
    CHECK(painted == 1);

    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_host_view_resize_updates_size_and_calls_the_callback) {
    Counter root;
    auto host = make_cpu_host(root);
    CHECK(host != nullptr);
    if (!host) return;
    int callbacks = 0;
    PluginViewHost::Size reported{};
    host->set_resize_callback([&](uint32_t width, uint32_t height) {
        ++callbacks;
        reported = {width, height};
    });
    NSView* view = (__bridge NSView*)host->native_handle();
    [view setFrameSize:NSMakeSize(211, 133)];
    CHECK(host->get_size().width == 211 && host->get_size().height == 133);
    CHECK(callbacks == 1);
    CHECK(reported.width == 211 && reported.height == 133);
    CHECK(root.bounds().width == 211 && root.bounds().height == 133);
    [view setFrameSize:NSMakeSize(211, 133)];
    host->set_size(180, 120);
    CHECK(callbacks == 1);
    host->set_resize_callback([&](uint32_t, uint32_t) { PluginViewHost::close(std::move(host)); });
    [view setFrameSize:NSMakeSize(212, 134)];
    CHECK(!host);
}

FRAMEWORK_TEST(a_mac_plugin_host_runs_its_idle_callback) {
    Counter root;
    auto host = make_cpu_host(root);
    CHECK(host != nullptr);
    if (!host) return;
    int calls = 0;
    NSWindow* window = hidden_window(160, 100);
    host->attach_to_parent((__bridge void*)window.contentView);
    host->set_idle_callback([&] {
        ++calls;
        host->set_idle_callback({});
    });
    NSDate* deadline = [NSDate dateWithTimeIntervalSinceNow:2.0];
    while (calls == 0 && deadline.timeIntervalSinceNow > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    CHECK(calls > 0);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_throwing_idle_callback_does_not_starve_a_pending_repaint) {
    Counter root;
    auto host = make_host(root, 160, 100);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window(160, 100);
    host->attach_to_parent((__bridge void*)window.contentView);
    settle();
    int calls = 0;
    int before = 0;
    host->set_idle_callback([&] {
        if (++calls == 1) {
            before = root.paints;
            host->repaint();
        }
        throw std::runtime_error("idle failure");
    });
    NSDate* deadline = [NSDate dateWithTimeIntervalSinceNow:5];
    while ((calls < 2 || root.paints == before) && deadline.timeIntervalSinceNow > 0) one_turn();
    host->set_idle_callback({});
    CHECK(detail::plugin_editor_frame_link_refreshes(*host) > 0);
    CHECK(calls >= 2);
    CHECK(root.paints > before);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(idle_survives_an_unavailable_display_link) {
    Counter root;
    auto host = make_cpu_host(root);
    CHECK(host != nullptr);
    if (!host) return;
    vellum::view::detail::disable_plugin_editor_frame_link_for_testing(*host);
    NSWindow* window = hidden_window(160, 100);
    int calls = 0;
    host->set_idle_callback([&] {
        CHECK([NSThread isMainThread]);
        if (++calls == 2) host->set_idle_callback({});
    });
    host->attach_to_parent((__bridge void*)window.contentView);
    NSDate* deadline = [NSDate dateWithTimeIntervalSinceNow:2];
    while (calls < 2 && deadline.timeIntervalSinceNow > 0) one_turn();
    settle();
    CHECK(calls == 2);
    CHECK(vellum::view::detail::plugin_editor_frame_link_refreshes(*host) == 0);
    host->set_idle_callback([&] { PluginViewHost::close(std::move(host)); });
    host->detach();
    settle();
    CHECK(host != nullptr);
    if (host) host->attach_to_parent((__bridge void*)window.contentView);
    deadline = [NSDate dateWithTimeIntervalSinceNow:2];
    while (host && deadline.timeIntervalSinceNow > 0) one_turn();
    CHECK(!host);
    settle();
    host.reset();
    [window close];
}

bool reject_recording(bool) { return false; }

// Graphite rejects every recording while one of these is alive, so a frame
// fails after the host has begun it and never reaches output.
struct RejectedFrames {
    RejectedFrames() {
        vellum::render::SkiaSurface::set_insert_outcome_hook_for_testing(reject_recording);
    }
    ~RejectedFrames() { vellum::render::SkiaSurface::set_insert_outcome_hook_for_testing(nullptr); }
};

FRAMEWORK_TEST(a_queued_repaint_survives_a_paint_that_does_not_reach_output) {
    // A repaint request queues a frame; a paint the host makes itself before
    // that frame runs answers it. When that paint does not reach output, the
    // queued frame still runs and presents.
    Counter root;
    auto host = make_host(root, 350, 551);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window(700, 1100);
    host->attach_to_parent((__bridge void*)window.contentView);
    settle();

    // Control: a request on its own presents one queued frame.
    std::size_t before = host->presented_frame_count();
    root.request_repaint();
    settle();
    CHECK(host->presented_frame_count() == before + 1);

    // Control: a paint that reaches output answers the queued frame.
    before = host->presented_frame_count();
    root.request_repaint();
    CHECK(host->present_first_frame());
    settle();
    CHECK(host->presented_frame_count() == before + 1);

    before = host->presented_frame_count();
    root.request_repaint();
    bool reached = true;
    {
        const RejectedFrames rejected;
        reached = host->present_first_frame();
    }
    CHECK(!reached);
    CHECK(host->presented_frame_count() == before);
    settle();
    std::printf("queued frame after a failed paint: %zu present(s)\n",
                host->presented_frame_count() - before);
    CHECK(host->presented_frame_count() == before + 1);

    host->detach();
    host.reset();
    [window close];
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all();
    }
}
