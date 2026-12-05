// A plug-in editor that animates by asking for a repaint from its own paint()
// must not paint inside that paint. The host queues one frame on the main run
// loop instead, one display refresh after the paint began, so consecutive
// frames are a refresh apart, the animation advances at about the display
// rate, and nothing recurses. A queued frame does nothing once the host is
// gone or its view is detached.
//
// The editor attaches into a borderless window that is never ordered in.
// Frames are driven by running the main run loop.

#include "frame_timing_environment.hpp"
#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <pthread/qos.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <memory>
#include <string>
#include <vector>

namespace {

using namespace vellum::view;

// Counts its paints and how deeply they nest. While `animating`, each paint
// asks for the next frame. The request is made only from an outermost paint,
// so a host that paints synchronously nests exactly once and the depth check
// fails instead of the stack overflowing.
class Animator : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        ++depth;
        max_depth = std::max(max_depth, depth);
        ++paints;
        if (depth == 1) painted_at.push_back(std::chrono::steady_clock::now());
        if (depth == 1) {
            if (animating) request_repaint();
            if (present_from_paint) {
                present_from_paint = false;
                if (PluginViewHost* host = plugin_view_host()) host->present_first_frame();
            }
        }
        --depth;
    }
    int depth = 0;
    int max_depth = 0;
    int paints = 0;
    std::vector<std::chrono::steady_clock::time_point> painted_at;
    bool animating = false;
    bool present_from_paint = false;
};

std::unique_ptr<PluginViewHost> make_host(View& root) {
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    return PluginViewHost::create(root, options);
}

NSWindow* hidden_window() {
    // Never ordered in: nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 120, 80)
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

// One pass of the main run loop, waiting up to 10 ms for work. A pass is not
// a frame boundary: the host's frames are run-loop blocks, which do not end a
// pass, so a pass that overruns its limit (the timeout fires late on a loaded
// machine) can run two frames that are a refresh apart.
void one_turn() {
    [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                             beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
}

constexpr int kTurns = 20;

double display_fps() {
    NSScreen* screen = [NSScreen mainScreen];
    return screen && screen.maximumFramesPerSecond > 0
               ? static_cast<double>(screen.maximumFramesPerSecond)
               : 60.0;
}

// The shortest time between two consecutive paints from `first` on.
double shortest_gap_ms(const Animator& view, std::size_t first) {
    double shortest = 1e9;
    for (std::size_t i = first + 1; i < view.painted_at.size(); ++i)
        shortest = std::min(shortest, std::chrono::duration<double, std::milli>(
                                          view.painted_at[i] - view.painted_at[i - 1])
                                          .count());
    return shortest;
}

FRAMEWORK_TEST(a_view_that_repaints_from_paint_attaches_without_recursing) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();

    host->attach_to_parent((__bridge void*)window.contentView);
    std::printf("attach: %d paint(s), max depth %d\n", root.paints, root.max_depth);
    CHECK(root.max_depth == 1);
    CHECK(root.paints == 1);

    // Consecutive frames are paced a display refresh apart, never painted
    // back to back, and the animation keeps advancing.
    const int before = root.paints;
    const std::size_t first = root.painted_at.size() - 1;  // the attach paint
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:0.3];
    while ([end timeIntervalSinceNow] > 0) one_turn();
    const double refresh_ms = 1000.0 / display_fps();
    const double shortest = shortest_gap_ms(root, first);
    std::printf("0.3 s: %d paint(s), shortest gap %.2f ms (refresh %.2f ms), max depth %d\n",
                root.paints - before, shortest, refresh_ms, root.max_depth);
    CHECK(root.max_depth == 1);
    // The host starts the next frame one refresh after the previous frame
    // started. The view paints later in each frame, after the host's own work
    // (focus sync, layout, acquiring a drawable), which takes up to a few
    // milliseconds on a loaded machine, so a gap measured here can fall short
    // of a refresh by that much. Painting back to back leaves well under a
    // millisecond.
    if (framework_test::frame_timing_bound_applies("paints at least half a refresh apart"))
        CHECK(shortest >= 0.5 * refresh_ms);
    CHECK(root.paints - before >= 5);  // control: the animation advanced

    root.animating = false;
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(an_animating_view_paints_about_once_per_display_frame) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    const int before = root.paints;
    const std::size_t presented = host->presented_frame_count();
    const double seconds = 0.5;
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while ([end timeIntervalSinceNow] > 0) one_turn();
    const int painted = root.paints - before;
    NSScreen* screen = [NSScreen mainScreen];
    const double fps = screen && screen.maximumFramesPerSecond > 0
                           ? static_cast<double>(screen.maximumFramesPerSecond)
                           : 60.0;
    std::printf("animating for %.1f s: %d paint(s), %.0f per second, display %.0f fps\n",
                seconds, painted, painted / seconds, fps);
    // Paced by the display, not by how fast the main queue spins.
    CHECK(painted <= static_cast<int>(1.5 * fps * seconds) + 2);
    CHECK(painted >= static_cast<int>(fps * seconds / 4));  // control: it animated
    // Each paint reached the screen's drawable, not only the canvas.
    CHECK(host->presented_frame_count() - presented >= static_cast<std::size_t>(painted) - 1);
    root.animating = false;
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

// An embedding may run its event loop from inside a block on the main dispatch
// queue, pumping the run loop by hand. The main queue is serial, so nothing
// else queued there runs until that block returns; the editor must still
// present frames.
FRAMEWORK_TEST(an_animating_view_presents_while_the_loop_runs_inside_a_main_queue_block) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    PluginViewHost* raw = host.get();
    Animator* animator = &root;
    __block std::size_t presented_before = 0;
    __block std::size_t presented_after = 0;
    __block int painted = 0;
    __block bool done = false;
    dispatch_async(dispatch_get_main_queue(), ^{
        raw->attach_to_parent((__bridge void*)window.contentView);
        presented_before = raw->presented_frame_count();
        const int paints = animator->paints;
        NSDate* end = [NSDate dateWithTimeIntervalSinceNow:0.3];
        while ([end timeIntervalSinceNow] > 0) one_turn();
        presented_after = raw->presented_frame_count();
        painted = animator->paints - paints;
        animator->animating = false;
        done = true;
    });
    NSDate* limit = [NSDate dateWithTimeIntervalSinceNow:5.0];
    while (!done && [limit timeIntervalSinceNow] > 0) one_turn();
    std::printf("inside a main-queue block: %d paint(s), %zu presented in 0.3 s\n", painted,
                presented_after - presented_before);
    CHECK(done);
    CHECK(presented_after - presented_before >= 5);
    for (int i = 0; i < 5; ++i) one_turn();
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(an_idle_view_stops_painting_after_attach) {
    // Control for the test above: with no repaint asked for, the host does not
    // keep painting on its own.
    Animator root;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 5; ++i) one_turn();
    const int settled = root.paints;
    for (int i = 0; i < kTurns; ++i) one_turn();
    std::printf("idle: %d paint(s) after attach, %d more over %d turns\n", settled,
                root.paints - settled, kTurns);
    CHECK(settled <= 2);
    CHECK(root.paints == settled);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(repaint_requests_coalesce_into_one_queued_frame) {
    Animator root;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 5; ++i) one_turn();

    const int before = root.paints;
    for (int i = 0; i < 10; ++i) host->repaint();
    CHECK(root.paints == before);  // a request returns without painting
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.paints == before + 1);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_present_from_paint_is_deferred_to_the_next_frame) {
    Animator root;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 5; ++i) one_turn();

    const int before = root.paints;
    root.present_from_paint = true;
    host->repaint();
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.max_depth == 1);
    CHECK(root.paints == before + 2);  // the requested frame, then the deferred one
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_frame_queued_before_the_host_is_destroyed_does_nothing) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);  // queues the next frame
    const int paints = root.paints;
    host.reset();
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.paints == paints);
    [window close];
}

FRAMEWORK_TEST(a_frame_queued_before_detach_paints_nothing) {
    Animator root;
    root.animating = true;
    auto host = make_host(root);
    if (!has_gpu(host.get())) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);  // queues the next frame
    one_turn();
    const int attached = root.paints;
    CHECK(attached >= 1);
    host->detach();
    const int paints = root.paints;
    for (int i = 0; i < 5; ++i) one_turn();
    CHECK(root.paints == paints);
    root.animating = false;
    host.reset();
    [window close];
}

// main() raises its thread to user-interactive QoS before the cases run. The
// environment the timing bounds read must still be the one the process
// started with, or a utility-QoS launch would look like an app and have its
// bounds enforced.
FRAMEWORK_TEST(timing_bounds_read_the_scheduling_the_process_started_with) {
    CHECK(qos_class_self() == QOS_CLASS_USER_INTERACTIVE);  // control: the raise happened
    CHECK(framework_test::startup_environment().qos == qos_class_main());
}

} // namespace

int main(int argc, char** argv) {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    framework_test::print_frame_timing_environment();
    // Frame timing is measured at the QoS AppKit gives an app's main thread.
    pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all(argc, argv);
    }
}
