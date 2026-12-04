// The GPU window host keeps a repaint a view asks for from its own paint(): a
// view that animates that way gets one frame per vsync instead of freezing
// after its first frame, and a view that asks for nothing stops painting.
//
// The window is created hidden and never ordered in. Its frames come from the
// hidden-window frame timer, which drives the same frame callback the display
// link does.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#import <AppKit/AppKit.h>

#include <algorithm>
#include <cstdio>
#include <memory>
#include <string>

namespace {

using namespace vellum::view;

void stop_application() {
    [NSApp stop:nil];
    // -stop: takes effect after the next event, so post one.
    [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                        location:NSZeroPoint
                                   modifierFlags:0
                                       timestamp:0
                                    windowNumber:0
                                         context:nil
                                         subtype:0
                                           data1:0
                                           data2:0]
             atStart:NO];
}

// Counts its paints and how deeply they nest. While animating, each paint asks
// for the next frame; it stops the run once it has painted `target` times.
class Animator : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        ++depth;
        max_depth = std::max(max_depth, depth);
        ++paints;
        if (animating) {
            if (paints >= target) {
                animating = false;
                stop_application();
            } else {
                request_repaint();
            }
        }
        --depth;
    }
    int depth = 0;
    int max_depth = 0;
    int paints = 0;
    int target = 0;
    bool animating = false;
};

std::unique_ptr<WindowHost> make_hidden_host(View& root) {
    WindowOptions options;
    options.title = "paint request";
    options.width = 200;
    options.height = 100;
    options.use_gpu = true;
    options.initially_hidden = true;
    return WindowHost::create(root, options);
}

// Ends the run after `seconds` whether or not the view stopped it.
NSTimer* arm_deadline(double seconds, bool* timed_out) {
    return [NSTimer scheduledTimerWithTimeInterval:seconds
                                           repeats:NO
                                             block:^(NSTimer*) {
                                                 *timed_out = true;
                                                 stop_application();
                                             }];
}

FRAMEWORK_TEST(a_view_that_repaints_from_paint_keeps_animating) {
    [NSApplication sharedApplication];
    Animator root;
    root.animating = true;
    root.target = 20;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr);
    if (!host) return;
    CHECK(host->is_gpu_backed());
    root.set_bounds({0, 0, 200, 100});
    host->repaint();

    bool timed_out = false;
    NSTimer* deadline = arm_deadline(10.0, &timed_out);
    host->run_event_loop_until([] { return true; });
    [deadline invalidate];
    std::printf("animating: %d paint(s), max depth %d, timed out %d\n", root.paints,
                root.max_depth, timed_out ? 1 : 0);
    CHECK(!timed_out);
    CHECK(root.paints >= root.target);
    CHECK(root.max_depth == 1);
    host.reset();
}

FRAMEWORK_TEST(an_idle_view_stops_painting) {
    // Control for the test above: with no repaint asked for, the host does not
    // keep painting on its own.
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr);
    if (!host) return;
    root.set_bounds({0, 0, 200, 100});
    host->repaint();

    bool settle_timed_out = false;
    NSTimer* settle = arm_deadline(0.3, &settle_timed_out);
    host->run_event_loop_until([] { return true; });
    [settle invalidate];
    const int settled = root.paints;

    bool timed_out = false;
    NSTimer* deadline = arm_deadline(0.5, &timed_out);
    host->run_event_loop_until([] { return true; });
    [deadline invalidate];
    std::printf("idle: %d paint(s) to settle, %d more in 0.5 s\n", settled,
                root.paints - settled);
    CHECK(settled >= 1);
    CHECK(root.paints - settled <= 1);
    host.reset();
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
