// The GPU window host keeps a repaint a view asks for from its own paint(): a
// view that animates that way gets one frame per vsync instead of freezing
// after its first frame, and a view that asks for nothing stops painting. Once a
// window's close callback has run it paints nothing more until its loop runs
// again. A window whose GPU fails to start at first draws once a later try
// succeeds.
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
#import <objc/message.h>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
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

// Runs the host's loop for `seconds` and returns how often `root` painted.
int paints_during(double seconds, WindowHost& host, const Animator& root) {
    const int before = root.paints;
    bool timed_out = false;
    NSTimer* deadline = arm_deadline(seconds, &timed_out);
    host.run_event_loop_until([] { return true; });
    [deadline invalidate];
    return root.paints - before;
}

// Creates a window whose first `failures` GPU starts fail, and runs it for `seconds`.
struct FailedStart {
    Animator root;
    std::unique_ptr<WindowHost> host;
    bool gpu_at_first = false;
    int paints = 0;

    FailedStart(const char* failures, double seconds) {
        [NSApplication sharedApplication];
        setenv("VELLUM_TEST_GPU_STARTS_FAIL", failures, 1);
        host = make_hidden_host(root);
        if (host) {
            gpu_at_first = host->is_gpu_backed();
            paints = paints_during(seconds, *host, root);
        }
        unsetenv("VELLUM_TEST_GPU_STARTS_FAIL");
    }
};

FRAMEWORK_TEST(a_window_draws_after_a_failed_gpu_start) {
    FailedStart window("1", 1.5);
    CHECK(window.host != nullptr);
    if (!window.host) return;
    CHECK(!window.gpu_at_first);
    CHECK(window.host->is_gpu_backed());
    CHECK(window.paints >= 1);
}

FRAMEWORK_TEST(a_gpu_that_never_starts_leaves_the_window_blank) {
    // Control for the test above: the setting does stop the GPU.
    FailedStart window("99", 1.5);
    CHECK(window.host != nullptr);
    if (!window.host) return;
    CHECK(!window.host->is_gpu_backed());
    CHECK(window.paints == 0);
}

// Counts paints, and the ones that land after its owner released it.
class CloseProbe : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        ++paints;
        if (released) ++paints_after_release;
    }
    std::atomic<int> paints{0};
    std::atomic<bool> released{false};
    std::atomic<int> paints_after_release{0};
};

FRAMEWORK_TEST(a_closed_window_paints_nothing_until_its_loop_runs_again) {
    [NSApplication sharedApplication];
    CloseProbe root;
    WindowOptions options;
    options.title = "closed window";
    options.width = 200;
    options.height = 100;
    options.use_gpu = true;
    options.initially_hidden = true;
    options.secondary_window = true; // closing it leaves the app loop to the test
    auto host = WindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    CHECK(host->is_gpu_backed());
    root.set_bounds({0, 0, 200, 100});

    // The close callback releases the tree's owner, as a standalone's does.
    CloseProbe* probe = &root;
    host->set_close_callback([probe] { probe->released = true; });
    NSWindow* window = (__bridge NSWindow*)host->native_window_handle();
    id delegate = window.delegate;
    CHECK(delegate != nil);

    // A repaint request every 20 ms keeps the frame gate open, so only a host
    // that stopped its frame sources can stay quiet.
    WindowHost* raw = host.get();
    NSTimer* requests = [NSTimer scheduledTimerWithTimeInterval:0.02
                                                        repeats:YES
                                                          block:^(NSTimer*) { raw->repaint(); }];
    __block int paints_at_close = -1;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 400 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        paints_at_close = probe->paints.load();
        reinterpret_cast<BOOL (*)(id, SEL, NSWindow*)>(objc_msgSend)(delegate, @selector(windowShouldClose:),
                                                                      window);
    });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1200 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        [requests invalidate];
        stop_application();
    });
    host->run_event_loop_until([] { return true; });
    [requests invalidate];

    std::printf("closed window: %d paint(s) before close, %d total, %d after release\n", paints_at_close,
                root.paints.load(), root.paints_after_release.load());
    CHECK(root.released.load());
    // Control: the same instrument saw frames paint while the window was open.
    CHECK(paints_at_close > 0);
    CHECK(root.paints.load() == paints_at_close);
    CHECK(root.paints_after_release.load() == 0);

    // Control in the other direction: entering the loop again drives frames
    // for the same window, so the quiet above was the close's doing.
    root.released = false;
    NSTimer* again = [NSTimer scheduledTimerWithTimeInterval:0.02
                                                     repeats:YES
                                                       block:^(NSTimer*) { raw->repaint(); }];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 400 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        [again invalidate];
        stop_application();
    });
    host->run_event_loop_until([] { return true; });
    [again invalidate];
    CHECK(root.paints.load() > paints_at_close);
    host.reset();
}

FRAMEWORK_TEST(a_closed_window_does_not_start_its_gpu_until_its_loop_runs_again) {
    [NSApplication sharedApplication];
    Animator root;
    WindowOptions options;
    options.title = "closed before its GPU started";
    options.width = 200;
    options.height = 100;
    options.use_gpu = true;
    options.initially_hidden = true;
    options.secondary_window = true;
    setenv("VELLUM_TEST_GPU_STARTS_FAIL", "1", 1);
    auto host = WindowHost::create(root, options);
    unsetenv("VELLUM_TEST_GPU_STARTS_FAIL");
    CHECK(host != nullptr && !host->is_gpu_backed());
    if (!host) return;

    host->set_close_callback([] {});  // the host counts as closed once this has run

    // Close it from inside the loop, before the second start is due.
    NSWindow* window = (__bridge NSWindow*)host->native_window_handle();
    dispatch_async(dispatch_get_main_queue(), ^{
        reinterpret_cast<BOOL (*)(id, SEL, NSWindow*)>(objc_msgSend)(window.delegate,
                                                                      @selector(windowShouldClose:), window);
    });
    CHECK(paints_during(1.5, *host, root) == 0);
    CHECK(!host->is_gpu_backed());

    // Control: opened again, the same window starts its GPU and draws.
    CHECK(paints_during(1.5, *host, root) >= 1);
    CHECK(host->is_gpu_backed());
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
