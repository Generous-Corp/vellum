// A click leaves a plug-in editor's frame rate where it was. After the press
// and release have painted, an idle editor paints nothing on its own, and an
// editor whose embedding asks for one frame per tick paints once per tick, as
// it did before the click. Nothing the host keeps running after a click may
// add frames of its own.
//
// The editor attaches into a borderless window that is never ordered in. The
// click goes through the host view's own -mouseDown: and -mouseUp:, the path
// AppKit delivers a click on.

#include "frame_timing_environment.hpp"
#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <cstdio>
#include <memory>
#include <string>

namespace {

using namespace vellum::view;

class Counter : public View {
public:
    void paint(vellum::canvas::Canvas&) override { ++paints; }
    int paints = 0;
};

constexpr float kWidth = 200;
constexpr float kHeight = 100;

struct Editor {
    std::unique_ptr<PluginViewHost> host;
    NSView* view = nil;
    NSWindow* window = nil;

    bool open(View& root) {
        PluginViewHost::Options options;
        options.size = {static_cast<uint32_t>(kWidth), static_cast<uint32_t>(kHeight)};
        options.use_gpu = true;
        options.background_rgb = 0x05070A;
        host = PluginViewHost::create(root, options);
        CHECK(host != nullptr && host->gpu_surface() != nullptr);
        if (!host || !host->gpu_surface()) return false;
        // Never ordered in: nothing reaches the screen.
        window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, kWidth, kHeight)
                                             styleMask:NSWindowStyleMaskBorderless
                                               backing:NSBackingStoreBuffered
                                                 defer:NO];
        window.releasedWhenClosed = NO;
        host->attach_to_parent((__bridge void*)window.contentView);
        view = (__bridge NSView*)host->native_handle();
        CHECK(!window.visible);
        return true;
    }

    // A press and release on an empty part of the editor.
    void click(CGFloat x, CGFloat y_from_top) {
        [view mouseDown:mouse_at(NSEventTypeLeftMouseDown, x, y_from_top)];
        [view mouseUp:mouse_at(NSEventTypeLeftMouseUp, x, y_from_top)];
    }

    NSEvent* mouse_at(NSEventType type, CGFloat x, CGFloat y_from_top) {
        const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
        const NSPoint in_window = [view convertPoint:in_view toView:nil];
        return [NSEvent mouseEventWithType:type
                                  location:in_window
                             modifierFlags:0
                                 timestamp:0
                              windowNumber:window.windowNumber
                                   context:nil
                               eventNumber:0
                                clickCount:1
                                  pressure:type == NSEventTypeLeftMouseDown ? 1.0f : 0.0f];
    }

    void close() {
        host->detach();
        host.reset();
        [window close];
    }
};

// Runs the main run loop for `seconds`, however much work keeps arriving.
void run_main_loop_for(double seconds) {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while ([end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

double display_fps() {
    NSScreen* screen = [NSScreen mainScreen];
    return screen && screen.maximumFramesPerSecond > 0
               ? static_cast<double>(screen.maximumFramesPerSecond)
               : 60.0;
}

constexpr double kIdleSeconds = 0.5;

FRAMEWORK_TEST(an_idle_editor_paints_nothing_after_a_click) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);  // the frames attaching queued

    int start = root.paints;
    run_main_loop_for(kIdleSeconds);
    const int before_click = root.paints - start;

    start = root.paints;
    editor.click(150, 50);
    // The frames the press and release asked for: the first, however late,
    // then time for the rest.
    framework_test::run_main_loop_until([&] { return root.paints > start; });
    run_main_loop_for(0.2);
    const int for_click = root.paints - start;

    start = root.paints;
    run_main_loop_for(kIdleSeconds);
    const int after_click = root.paints - start;
    std::printf("idle %.1f s: %d paint(s) before the click, %d for it, %d after it\n",
                kIdleSeconds, before_click, for_click, after_click);
    CHECK(before_click == 0);
    CHECK(for_click >= 1);  // control: the click reached the host and painted
    CHECK(after_click == 0);
    editor.close();
}

FRAMEWORK_TEST(an_editor_ticked_once_per_frame_keeps_its_rate_after_a_click) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);

    // The embedding's idle tick: one repaint request per display frame, the
    // way a plug-in format's editor timer asks. A busy machine fires it late
    // and less often, so paints are compared with the ticks that fired.
    const double fps = display_fps();
    Counter* counter = &root;
    __block int ticks = 0;
    NSTimer* tick = [NSTimer scheduledTimerWithTimeInterval:1.0 / fps
                                                    repeats:YES
                                                      block:^(NSTimer*) {
                                                          ++ticks;
                                                          counter->request_repaint();
                                                      }];
    run_main_loop_for(0.1);

    // Each stretch runs until the timer has fired kTicks times.
    constexpr int kTicks = 15;
    const int* fired_so_far = &ticks;  // the timer has its copy of `ticks` already
    const auto ticked_stretch = [&](int& paints, int& fired) {
        const int start = root.paints;
        const int start_ticks = *fired_so_far;
        const framework_test::Stopwatch watch;
        framework_test::run_main_loop_until([&] {
            return *fired_so_far - start_ticks >= kTicks && root.paints - start >= 3;
        });
        paints = root.paints - start;
        fired = *fired_so_far - start_ticks;
        return watch.seconds();
    };
    int before_click = 0, ticks_before = 0, after_click = 0, ticks_after = 0;
    const double seconds_before = ticked_stretch(before_click, ticks_before);
    editor.click(150, 50);
    run_main_loop_for(0.1);
    const double seconds_after = ticked_stretch(after_click, ticks_after);
    [tick invalidate];
    std::printf("ticked at %.0f fps: %d paint(s) for %d tick(s) in %.2f s before the click, "
                "%d for %d in %.2f s after it\n",
                fps, before_click, ticks_before, seconds_before, after_click, ticks_after,
                seconds_after);
    // control: it ticked and painted
    CHECK(ticks_before >= kTicks && before_click >= 3);
    CHECK(ticks_after >= kTicks && after_click >= 3);
    CHECK(before_click <= ticks_before + 1);
    // Still at most one paint per tick, and never more than one per refresh
    // that passed.
    CHECK(after_click <= ticks_after + 1);
    CHECK(after_click <= framework_test::paced_frame_limit(seconds_after));
    run_main_loop_for(0.1);
    editor.close();
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    framework_test::print_frame_timing_environment();
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all();
    }
}
