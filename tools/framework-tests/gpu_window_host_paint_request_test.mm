// The GPU window host keeps a repaint a view asks for from its own paint(): a
// view that animates that way gets one frame per vsync instead of freezing
// after its first frame, and a view that asks for nothing stops painting. Once a
// window's close callback has run it paints nothing more until its loop runs
// again. A window whose GPU fails to start at first draws once a later try
// succeeds. A frame that Dawn always rejects is tried a few times, not for ever.
//
// The window starts hidden. Except for the show test, its frames come from the
// hidden-window frame timer, which drives the same frame callback the display
// link does.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#include "webgpu/webgpu_cpp.h"

#import <AppKit/AppKit.h>
#import <objc/message.h>
#import <objc/runtime.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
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

// Makes Dawn reject the next `rejections_left` frames, by writing past the end
// of a buffer with each submission.
wgpu::Queue rejecting_queue;
wgpu::Buffer rejecting_buffer;
int rejections_left = 0;
bool write_past_end(bool accepted) {
    if (rejections_left == 0) return accepted;
    --rejections_left;
    const std::uint32_t value = 0;
    rejecting_queue.WriteBuffer(rejecting_buffer, 64, &value, sizeof(value));
    return accepted;
}

constexpr int always = 1000000;

void start_rejecting(WindowHost& host) {
    const auto& device = *static_cast<wgpu::Device*>(host.gpu_surface()->dawn_device_handle());
    wgpu::BufferDescriptor small{};
    small.size = 4;
    small.usage = wgpu::BufferUsage::CopyDst;
    rejecting_buffer = device.CreateBuffer(&small);
    rejecting_queue = device.GetQueue();
    rejections_left = always;
    vellum::render::SkiaSurface::set_insert_outcome_hook_for_testing(write_past_end);
}

void stop_rejecting() {
    vellum::render::SkiaSurface::set_insert_outcome_hook_for_testing(nullptr);
    rejecting_queue = nullptr;
    rejecting_buffer = nullptr;
}

FRAMEWORK_TEST(a_frame_that_is_always_rejected_is_tried_a_few_times_only) {
    using vellum::render::FrameRetry;
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    host->repaint();
    CHECK(paints_during(0.5, *host, root) >= 1);
    CHECK(host->last_frame_gpu_submission_observed());

    start_rejecting(*host);
    host->repaint();
    const int tries = paints_during(2.0, *host, root);
    CHECK(!host->last_frame_gpu_submission_observed());
    const int later = paints_during(1.0, *host, root);
    stop_rejecting();
    std::printf("rejected: %d paint(s), then %d\n", tries, later);
    CHECK(tries == 1 + static_cast<int>(FrameRetry::limit));
    CHECK(later == 0);

    // The next real repaint draws, and a new failure would be retried again.
    host->repaint();
    CHECK(paints_during(0.5, *host, root) == 1);
    CHECK(host->last_frame_gpu_submission_observed());
    host.reset();
}

// Rejects every frame of a view that never stops asking for the next one, then
// lets one through. `ask` makes the view animate.
template <typename Ask>
void check_animation_is_tried_a_few_times_only(const char* name, Ask&& ask) {
    using vellum::render::FrameRetry;
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    ask(root);
    host->repaint();
    CHECK(paints_during(0.5, *host, root) > 5);  // control: it does animate

    start_rejecting(*host);
    const int tries = paints_during(2.0, *host, root);
    const int later = paints_during(1.0, *host, root);
    stop_rejecting();
    std::printf("rejected animation (%s): %d paint(s), then %d\n", name, tries, later);
    CHECK(tries == 1 + static_cast<int>(FrameRetry::limit));
    CHECK(later == 0);

    // The next real repaint draws, and the animation goes on.
    host->repaint();
    CHECK(paints_during(0.5, *host, root) > 5);
    CHECK(host->last_frame_gpu_submission_observed());
    host.reset();
}

FRAMEWORK_TEST(an_animation_whose_frames_are_always_rejected_is_tried_a_few_times_only) {
    check_animation_is_tried_a_few_times_only(
        "continuous view", [](Animator& view) { view.set_continuous_repaint(true); });
    check_animation_is_tried_a_few_times_only("asks from paint", [](Animator& view) {
        view.animating = true;
        view.target = 1000000;
    });
}

FRAMEWORK_TEST(a_repaint_asked_for_at_every_tick_is_paced_while_frames_are_rejected) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    WindowHost* raw = host.get();
    host->set_idle_callback([raw] { raw->repaint(); });
    CHECK(paints_during(0.5, *host, root) > 5);  // control: every tick draws

    start_rejecting(*host);
    const int tries = paints_during(3.0, *host, root);
    stop_rejecting();
    std::printf("rejected requests: %d paint(s) in 3 s\n", tries);
    CHECK(tries >= 4);   // it does not give up while something asks,
    CHECK(tries <= 11);  // and draws once per 300 ms at most
    CHECK(paints_during(1.0, *host, root) > 5);
    CHECK(host->last_frame_gpu_submission_observed());
    host.reset();
}

FRAMEWORK_TEST(show_restarts_exhausted_retries_on_an_initially_hidden_window) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    start_rejecting(*host);
    host->repaint();
    CHECK(paints_during(2.0, *host, root) ==
          1 + static_cast<int>(vellum::render::FrameRetry::limit));
    CHECK(paints_during(0.5, *host, root) == 0);
    CHECK(!host->last_frame_gpu_submission_observed());

    // Reject the first frame after show too, so success needs a fresh retry budget.
    rejections_left = 1;
    const int before = root.paints;
    host->show();
    paints_during(1.0, *host, root);
    CHECK(rejections_left == 0);
    CHECK(root.paints >= before + 2);
    CHECK(host->last_frame_gpu_submission_observed());
    stop_rejecting();
    host.reset();
}

// Observe completed paints on idle ticks without asking for another repaint.
// A busy run loop can deliver retries much later than their scheduled delay.
void expect_paints(WindowHost& host, const Animator& root, int count) {
    const int target = root.paints + count;
    host.set_idle_callback([&root, target] {
        if (root.paints >= target) stop_application();
    });
    const int actual = paints_during(10.0, host, root);
    host.set_idle_callback({});
    CHECK(actual == count);
}

FRAMEWORK_TEST(a_resize_gets_its_own_retries) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    start_rejecting(*host);
    host->repaint();
    expect_paints(*host, root, 1 + static_cast<int>(vellum::render::FrameRetry::limit));
    CHECK(paints_during(0.5, *host, root) == 0);  // the retries are used up

    rejections_left = 1;
    host->request_content_size(240, 120);
    CHECK(rejections_left == 0);  // the resize drew at once, and that frame was rejected
    CHECK(!host->last_frame_gpu_submission_observed());
    expect_paints(*host, root, 1);  // only the retry remains
    CHECK(host->last_frame_gpu_submission_observed());
    stop_rejecting();
    host.reset();
}

// Replaces a method until the end of the scope.
struct ScopedMethod {
    Method method;
    IMP replacement;
    IMP previous;
    ScopedMethod(Class type, SEL selector, id block)
        : method(class_getInstanceMethod(type, selector)),
          replacement(imp_implementationWithBlock(block)),
          previous(method_setImplementation(method, replacement)) {}
    ~ScopedMethod() {
        method_setImplementation(method, previous);
        imp_removeBlock(replacement);
    }
};

FRAMEWORK_TEST(a_scale_change_gets_its_own_retries) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    start_rejecting(*host);
    host->repaint();
    paints_during(2.0, *host, root);
    CHECK(paints_during(0.5, *host, root) == 0);  // the retries are used up

    rejections_left = 1;
    NSWindow* window = (__bridge NSWindow*)host->native_window_handle();
    const CGFloat scale = window.backingScaleFactor == 3.0 ? 2.0 : 3.0;
    // Moving the window to a screen of another scale reports a new scale and
    // tells the view. AppKit observes the window, so its class stays as it is:
    // a window whose class was exchanged crashes when it is released.
    const ScopedMethod scaled(object_getClass(window), @selector(backingScaleFactor), ^CGFloat(id) { return scale; });
    [window.contentView viewDidChangeBackingProperties];
    CHECK(paints_during(1.0, *host, root) == 2);  // the rejected frame and its retry
    CHECK(rejections_left == 0);
    CHECK(host->last_frame_gpu_submission_observed());
    stop_rejecting();
    host.reset();
}

FRAMEWORK_TEST(a_frame_without_a_canvas_is_retried_after_the_delay) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    host->repaint();
    CHECK(paints_during(0.5, *host, root) >= 1);

    // Running out of memory between two frames gives the next one no canvas.
    static_cast<wgpu::Device*>(host->gpu_surface()->dawn_device_handle())
        ->InjectError(wgpu::ErrorType::OutOfMemory, "between two frames");
    host->repaint();
    CHECK(paints_during(0.15, *host, root) == 0);  // not again at the next vsync
    CHECK(paints_during(1.0, *host, root) == 1);
    CHECK(host->last_frame_gpu_submission_observed());
    host.reset();
}

FRAMEWORK_TEST(a_retained_metal_view_disconnects_from_the_closed_host) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    NSWindow* window = (__bridge NSWindow*)host->native_window_handle();
    NSView* view = window.contentView;
    CHECK([view valueForKey:@"backingChangedBlock"] != nil);
    host.reset();
    CHECK(window.delegate == nil);
    CHECK([view valueForKey:@"backingChangedBlock"] == nil);
    CHECK([view valueForKey:@"repaintBlock"] == nil);
    // Never call into a dangling block on a failing build.
    if (![view valueForKey:@"backingChangedBlock"])
        [view viewDidChangeBackingProperties];
}

void check_hidden_cache(bool hide_in_paint) {
    [NSApplication sharedApplication];
    // A blurred layer leaves scratch textures in the cache. Back-buffer
    // readback waits for their use to finish without showing the window.
    struct Glow : View {
        WindowHost* hide_on_paint = nullptr;
        int paints = 0;
        void paint(vellum::canvas::Canvas& canvas) override {
            ++paints;
            canvas.save_layer(0, 0, bounds().width, bounds().height, 1.0f, 8.0f);
            canvas.set_fill_color(vellum::canvas::Color::hex(0xF0D020));
            canvas.fill_rect(20, 20, 160, 60);
            canvas.restore();
            if (hide_on_paint) {
                hide_on_paint->hide();
                hide_on_paint = nullptr;
            }
        }
    } root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    host->repaint();
    CHECK(!host->capture_back_buffer_png().empty());
    CHECK(root.paints > 0);
    const auto before = vellum::view::detail::mac_window_cache_bytes_for_testing(*host);
    CHECK(before.purgeable > 0);
    if (hide_in_paint) {
        root.hide_on_paint = host.get();
        host->repaint();
        CHECK(!host->capture_back_buffer_png().empty());
        CHECK(root.hide_on_paint == nullptr);
    } else {
        host->hide();
    }
    const auto after = vellum::view::detail::mac_window_cache_bytes_for_testing(*host);
    CHECK(after.budgeted < before.budgeted);
    CHECK(after.purgeable == 0);
    const int paints = root.paints;
    host->repaint();
    CHECK(!host->capture_back_buffer_png().empty());
    CHECK(root.paints > paints);
    CHECK(host->last_frame_gpu_submission_observed());
    host.reset();
}

FRAMEWORK_TEST(a_hidden_editor_releases_purgeable_gpu_memory) {
    check_hidden_cache(false);
}

FRAMEWORK_TEST(hiding_during_paint_trims_after_the_frame) {
    check_hidden_cache(true);
}

FRAMEWORK_TEST(a_failed_paint_releases_its_canvas_before_trimming) {
    [NSApplication sharedApplication];
    struct Interrupted : View {
        struct Failure {};
        bool interrupt = false;
        bool nested = false;
        void paint(vellum::canvas::Canvas& canvas) override {
            if (interrupt) {
                interrupt = false;
                window_host()->hide();
                throw Failure{};
            }
            if (nested) {
                nested = false;
                CHECK(window_host()->capture_back_buffer_png().empty());
                window_host()->hide();
            }
            canvas.save_layer(0, 0, bounds().width, bounds().height, 1.0f, 8.0f);
            canvas.fill_rect(20, 20, 160, 60);
            canvas.restore();
        }
    } root;
    auto host = make_hidden_host(root);
    CHECK(host && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    CHECK(!host->capture_back_buffer_png().empty());
    const auto cache = [&] { return detail::mac_window_cache_bytes_for_testing(*host); };
    CHECK(cache().purgeable > 0);
    root.interrupt = true;
    try {
        host->capture_back_buffer_png();
        CHECK(false);
    } catch (const Interrupted::Failure&) {
    }
    CHECK(cache().purgeable == 0);
    if (cache().purgeable != 0) return;  // a stale canvas is unsafe to reenter
    root.nested = true;
    CHECK(!host->capture_back_buffer_png().empty());
    CHECK(!root.nested);
    CHECK(cache().purgeable == 0);
    CHECK(!host->capture_back_buffer_png().empty());
    CHECK(host->last_frame_gpu_submission_observed());
}

// Exercise the normal startup path without ordering a window or activating
// the test process. Record any attempt to enter the blocking application loop.
FRAMEWORK_TEST(closing_in_the_first_paint_skips_the_application_loop) {
    [NSApplication sharedApplication];
    __block bool ran = false;
    ScopedMethod run([NSApp class], @selector(run), ^(id) { ran = true; });
    ScopedMethod policy([NSApp class], @selector(setActivationPolicy:),
                        ^BOOL(id, NSApplicationActivationPolicy) { return NO; });
    ScopedMethod activate([NSApp class], @selector(activateIgnoringOtherApps:), ^(id, BOOL) {});
    for (bool gpu : {true, false}) {
        struct Closing : View {
            std::unique_ptr<WindowHost> owner;
            void paint(vellum::canvas::Canvas&) override {
                if (owner) WindowHost::close(std::move(owner));
            }
        } root;
        WindowOptions options;
        options.width = 200;
        options.height = 100;
        options.initially_hidden = false;
        options.use_gpu = gpu;
        root.owner = WindowHost::create(root, options);
        CHECK(root.owner && root.owner->is_gpu_backed() == gpu);
        if (!root.owner) return;
        root.set_bounds({0, 0, 200, 100});
        NSWindow* window = (__bridge NSWindow*)root.owner->native_window_handle();
        ScopedMethod order([window class], @selector(makeKeyAndOrderFront:), ^(NSWindow* w, id) {
            // The GPU host paints before ordering. Give the CPU view the
            // synchronous draw it can receive while being ordered.
            if (gpu) return;
            NSView* view = w.contentView;
            auto* bitmap = [view bitmapImageRepForCachingDisplayInRect:view.bounds];
            [view cacheDisplayInRect:view.bounds toBitmapImageRep:bitmap];
        });
        ran = false;
        root.owner->run_event_loop();
        CHECK(!window.visible);
        CHECK(!root.owner);
        CHECK(!root.window_host());
        CHECK(!ran);
    }
}

FRAMEWORK_TEST(closing_during_capture_defers_teardown) {
    [NSApplication sharedApplication];
    struct ClosingView final : View {
        std::unique_ptr<WindowHost> owner;
        bool painted = false;
        void paint(vellum::canvas::Canvas& canvas) override {
            if (!owner) return;
            painted = true;
            // An unguarded close would destroy the canvas still in use.
            CHECK(EditorCallScope::active());
            if (!EditorCallScope::active()) return;
            auto* original = owner.get();
            owner->hide();
            WindowHost::close(std::move(owner));
            CHECK(window_host() == original);
            canvas.fill_rect(0, 0, 10, 10);
        }
    } root;
    root.owner = make_hidden_host(root);
    CHECK(root.owner && root.owner->is_gpu_backed());
    if (!root.owner || !root.owner->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    root.owner->repaint();
    const auto png = root.owner->capture_back_buffer_png();
    CHECK(root.painted);
    CHECK(!png.empty());
    CHECK(!root.owner);
    CHECK(!root.window_host());
    root.owner.reset();
}

FRAMEWORK_TEST(a_closed_window_is_released_with_its_host) {
    [NSApplication sharedApplication];
    Animator root;
    for (bool gpu : {false, true}) {
        __weak NSWindow* window = nil;
        @autoreleasepool {
            WindowOptions options;
            options.use_gpu = gpu;
            options.initially_hidden = true;
            auto host = WindowHost::create(root, options);
            CHECK(host != nullptr);
            if (!host) return;
            CHECK(host->is_gpu_backed() == gpu);
            window = (__bridge NSWindow*)host->native_window_handle();
            CHECK(window != nil);
            CHECK(!window.visible);
            host.reset();
        }
        CHECK(window == nil);
    }
}

// Every submission runs out of GPU memory while `outages_left` lasts, so each of
// those frames ends in `recreate`, as it does while a lost device is not back.
WindowHost* outage_host = nullptr;
int outages_left = 0;
bool run_out_of_memory(bool accepted) {
    if (outages_left == 0) return accepted;
    --outages_left;
    static_cast<wgpu::Device*>(outage_host->gpu_surface()->dawn_device_handle())
        ->InjectError(wgpu::ErrorType::OutOfMemory, "an outage longer than the retry limit");
    return accepted;
}

FRAMEWORK_TEST(an_outage_longer_than_the_retry_limit_ends_in_a_drawn_frame) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    host->repaint();
    CHECK(paints_during(0.5, *host, root) >= 1);

    constexpr int outages = 2 * static_cast<int>(vellum::render::FrameRetry::limit);
    outage_host = host.get();
    outages_left = outages;
    vellum::render::SkiaSurface::set_insert_outcome_hook_for_testing(run_out_of_memory);
    host->repaint();  // the only request; every later frame is a retry
    const int tries = paints_during(4.0, *host, root);
    vellum::render::SkiaSurface::set_insert_outcome_hook_for_testing(nullptr);
    std::printf("outage: %d paint(s), %d outage(s) left\n", tries, outages_left);
    CHECK(outages_left == 0);
    CHECK(tries == outages + 1);
    CHECK(host->last_frame_gpu_submission_observed());
    host->show();
    CHECK(paints_during(0.5, *host, root) >= 1);
    outage_host = nullptr;
    host.reset();
}

FRAMEWORK_TEST(a_capture_of_a_rejected_frame_is_empty) {
    [NSApplication sharedApplication];
    Animator root;
    auto host = make_hidden_host(root);
    CHECK(host != nullptr && host->is_gpu_backed());
    if (!host || !host->is_gpu_backed()) return;
    root.set_bounds({0, 0, 200, 100});
    CHECK(!host->capture_back_buffer_png().empty());
    start_rejecting(*host);
    CHECK(host->capture_back_buffer_png().empty());
    stop_rejecting();
    CHECK(!host->capture_back_buffer_png().empty());
    host.reset();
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

int main(int argc, char** argv) {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        return framework_test::run_all(argc, argv);
    }
}
