// A plug-in editor's frames are paced by the display. The host gives the
// editor a FrameClock and, while something subscribes to it or animates, a
// display link bound to the editor's screen ticks the clock once per refresh
// and composites at most once per refresh, only when something is dirty. A
// repaint requested while the link runs waits for the next refresh instead of
// queuing a frame of its own, so a second source of repaints (an embedding's
// idle timer) adds no frames. Nothing subscribed or animating stops the link.
//
// The editor attaches into a borderless window that is never ordered in.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <objc/runtime.h>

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

// Calls to -setNeedsDisplay: on the host's own view: every one is an AppKit
// invalidation.
int g_invalidations = 0;

void count_invalidations(NSView* view) {
    Class cls = object_getClass(view);
    static Class counted = nil;
    if (counted == cls) return;
    counted = cls;
    Class parent = class_getSuperclass(cls);
    IMP inherited = class_getMethodImplementation(parent, @selector(setNeedsDisplay:));
    id block = ^(NSView* self_view, BOOL needs) {
        ++g_invalidations;
        reinterpret_cast<void (*)(id, SEL, BOOL)>(inherited)(self_view, @selector(setNeedsDisplay:),
                                                            needs);
    };
    const std::string types = std::string("v@:") + @encode(BOOL);
    if (!class_addMethod(cls, @selector(setNeedsDisplay:), imp_implementationWithBlock(block),
                         types.c_str()))
        method_setImplementation(class_getInstanceMethod(cls, @selector(setNeedsDisplay:)),
                                 imp_implementationWithBlock(block));
}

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
        view = (__bridge NSView*)host->native_handle();
        count_invalidations(view);
        host->attach_to_parent((__bridge void*)window.contentView);
        CHECK(!window.visible);
        return true;
    }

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

    std::size_t presents() const { return host->presented_frame_count(); }

    void close() {
        host->detach();
        host.reset();
        [window close];
    }
};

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

constexpr double kSeconds = 0.5;

// A subscriber with new data every tick, as an analyser with signal: it asks
// for a repaint from its tick.
int subscribe_dirtying(FrameClock& clock, View& view, int& ticks) {
    View* target = &view;
    int* counter = &ticks;
    return clock.subscribe([target, counter](float) {
        ++*counter;
        target->request_repaint();
        return true;
    });
}

FRAMEWORK_TEST(the_host_gives_the_editor_a_frame_clock_and_ticks_its_subscribers) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);

    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();  // a new subscriber kicks one frame

    const double fps = display_fps();
    run_main_loop_for(0.1);
    int start_ticks = ticks;
    std::size_t start = editor.presents();
    run_main_loop_for(kSeconds);
    const int ticks_before = ticks - start_ticks;
    const auto presents_before = editor.presents() - start;

    editor.click(150, 50);
    run_main_loop_for(0.1);
    start_ticks = ticks;
    start = editor.presents();
    run_main_loop_for(kSeconds);
    const int ticks_after = ticks - start_ticks;
    const auto presents_after = editor.presents() - start;
    clock->unsubscribe(id);
    std::printf("subscribed %.1f s at %.0f fps: %d tick(s) %zu present(s) before a click, "
                "%d tick(s) %zu present(s) after it\n",
                kSeconds, fps, ticks_before, presents_before, ticks_after, presents_after);
    // At least a third of the display rate: a loaded machine is late, never silent.
    const int floor = static_cast<int>(fps * kSeconds / 3);
    CHECK(ticks_before >= floor && static_cast<int>(presents_before) >= floor);
    CHECK(ticks_after >= floor && static_cast<int>(presents_after) >= floor);
    run_main_loop_for(0.1);
    editor.close();
}

FRAMEWORK_TEST(a_static_editor_and_an_unchanged_subscriber_present_nothing) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);

    std::size_t start = editor.presents();
    run_main_loop_for(kSeconds);
    const auto static_presents = editor.presents() - start;

    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    bool live = true;
    clock->subscribe([&ticks, &live](float) { ++ticks; return live; });  // never dirties
    root.request_repaint();
    run_main_loop_for(0.2);  // the kick frame

    start = editor.presents();
    int start_ticks = ticks;
    run_main_loop_for(kSeconds);
    const auto unchanged_presents = editor.presents() - start;
    const int ticked = ticks - start_ticks;
    live = false;
    run_main_loop_for(0.1);
    start_ticks = ticks;
    start = editor.presents();
    run_main_loop_for(kSeconds);
    const int ticked_after_done = ticks - start_ticks;
    const auto presents_after_done = editor.presents() - start;
    std::printf("static %.1f s: %zu present(s); unchanged subscriber: %d tick(s), %zu "
                "present(s); after it finished: %d tick(s), %zu present(s)\n",
                kSeconds, static_presents, ticked, unchanged_presents, ticked_after_done,
                presents_after_done);
    CHECK(static_presents == 0);
    CHECK(ticked >= static_cast<int>(display_fps() * kSeconds / 3));  // control: it ticked
    CHECK(unchanged_presents == 0);
    CHECK(ticked_after_done == 0);
    CHECK(presents_after_done == 0);
    editor.close();
}

// An activity probe alone (a view that looks each refresh and wakes itself
// when it has something to show) keeps the editor ticking without painting.
FRAMEWORK_TEST(an_activity_probe_is_pumped_each_refresh_without_painting) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int looks = 0;
    const int id = clock->subscribe_activity([&looks](float) { ++looks; });
    root.request_repaint();
    run_main_loop_for(0.2);
    const int start = looks;
    const std::size_t presents = editor.presents();
    run_main_loop_for(kSeconds);
    const int looked = looks - start;
    const auto painted = editor.presents() - presents;
    clock->unsubscribe_activity(id);
    run_main_loop_for(0.1);
    const int after = looks;
    run_main_loop_for(0.2);
    std::printf("activity probe %.1f s: %d look(s), %zu present(s); %d after it left\n",
                kSeconds, looked, painted, looks - after);
    CHECK(looked >= static_cast<int>(display_fps() * kSeconds / 3));
    CHECK(painted == 0);
    CHECK(looks == after);
    editor.close();
}

// The case an analyser in a plug-in meets: its subscriber dirties the editor
// every tick while the format's idle timer also asks for repaints, on its own
// unaligned period. The two sources together still present at most once per
// display refresh and leave AppKit's invalidation alone.
FRAMEWORK_TEST(a_second_repaint_source_adds_no_frames_while_a_subscriber_animates) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }

    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    Counter* counter = &root;
    __block int timer_fires = 0;
    NSTimer* idle = [NSTimer timerWithTimeInterval:0.016
                                           repeats:YES
                                             block:^(NSTimer*) {
                                                 ++timer_fires;
                                                 counter->request_repaint();
                                             }];
    [[NSRunLoop currentRunLoop] addTimer:idle forMode:NSRunLoopCommonModes];
    root.request_repaint();
    run_main_loop_for(0.2);

    const double seconds = 1.0;
    const double fps = display_fps();
    const std::size_t start = editor.presents();
    const int start_ticks = ticks;
    const int start_fires = timer_fires;
    const int start_invalidations = g_invalidations;
    run_main_loop_for(seconds);
    const auto presents = editor.presents() - start;
    const int ticked = ticks - start_ticks;
    const int fired = timer_fires - start_fires;
    const int invalidations = g_invalidations - start_invalidations;
    [idle invalidate];
    clock->unsubscribe(id);
    std::printf("%.1f s at %.0f fps with %d tick(s) and %d idle repaint(s): %zu present(s), "
                "%d invalidation(s)\n",
                seconds, fps, ticked, fired, presents, invalidations);
    CHECK(fired >= 20 && ticked >= static_cast<int>(fps * seconds / 3));  // control: both ran
    CHECK(static_cast<int>(presents) >= static_cast<int>(fps * seconds / 3));
    CHECK(static_cast<int>(presents) <= static_cast<int>(fps * seconds) + 2);
    CHECK(invalidations <= 2);
    run_main_loop_for(0.1);
    editor.close();
}

// An embedding may run its event loop from inside a block on the main dispatch
// queue; the display link must still reach the editor.
FRAMEWORK_TEST(a_subscriber_ticks_while_the_loop_runs_inside_a_main_queue_block) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int counted = 0;
    const int id = subscribe_dirtying(*clock, root, counted);
    Editor* e = &editor;
    __block std::size_t presents = 0;
    __block int ticked = 0;
    __block bool done = false;
    int* counted_ptr = &counted;
    Counter* counter = &root;
    dispatch_async(dispatch_get_main_queue(), ^{
        counter->request_repaint();
        const std::size_t start = e->presents();
        const int start_ticks = *counted_ptr;
        run_main_loop_for(0.3);
        presents = e->presents() - start;
        ticked = *counted_ptr - start_ticks;
        done = true;
    });
    NSDate* limit = [NSDate dateWithTimeIntervalSinceNow:5.0];
    while (!done && [limit timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    clock->unsubscribe(id);
    std::printf("inside a main-queue block: %d tick(s), %zu present(s) in 0.3 s\n", ticked,
                presents);
    CHECK(done);
    CHECK(ticked >= 5 && presents >= 5);
    run_main_loop_for(0.1);
    editor.close();
}

class DragCounter : public Counter {
public:
    void on_mouse_event(const MouseEvent& e) override {
        if (e.phase == MousePhase::drag) ++drags;
    }
    int drags = 0;
};

// While the link runs, drag motion is held and delivered once per refresh, so
// a burst of samples between two refreshes reaches the editor once.
FRAMEWORK_TEST(drag_motion_is_delivered_once_per_refresh_while_the_link_runs) {
    DragCounter root;
    root.set_bounds({0, 0, kWidth, kHeight});
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.2);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) { editor.close(); return; }
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    run_main_loop_for(0.2);

    [editor.view mouseDown:editor.mouse_at(NSEventTypeLeftMouseDown, 20, 50)];
    for (int i = 0; i < 10; ++i)
        [editor.view mouseDragged:editor.mouse_at(NSEventTypeLeftMouseDragged, 21 + i, 50)];
    const int delivered_at_once = root.drags;
    run_main_loop_for(0.1);
    const int delivered = root.drags;
    [editor.view mouseUp:editor.mouse_at(NSEventTypeLeftMouseUp, 31, 50)];
    clock->unsubscribe(id);
    std::printf("10 drag samples: %d delivered at once, %d by the next refreshes\n",
                delivered_at_once, delivered);
    CHECK(delivered_at_once == 0);
    CHECK(delivered >= 1 && delivered <= 2);
    run_main_loop_for(0.1);
    editor.close();
}

// An AU host closes an editor by taking the editor's container out of its
// window: the editor's view keeps its superview, and the editor lives until the
// container is released. Nothing it paints there is composited, so an editor
// that animates stops painting, and paints again once it is back in a window.
FRAMEWORK_TEST(an_editor_taken_out_of_its_window_with_its_container_stops_painting) {
    Counter root;
    PluginViewHost::Options options;
    options.size = {static_cast<uint32_t>(kWidth), static_cast<uint32_t>(kHeight)};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    if (!host || !host->gpu_surface()) return;
    // Never ordered in: nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, kWidth, kHeight)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    NSView* container = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, kWidth, kHeight)];
    [window.contentView addSubview:container];
    host->attach_to_parent((__bridge void*)container);
    run_main_loop_for(0.1);

    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) return;
    int ticks = 0;
    const int id = subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    run_main_loop_for(0.1);
    const int floor = static_cast<int>(display_fps() * kSeconds / 3);

    std::size_t start = host->presented_frame_count();
    run_main_loop_for(kSeconds);
    const auto animating = host->presented_frame_count() - start;

    [container removeFromSuperview];
    NSView* view = (__bridge NSView*)host->native_handle();
    CHECK(view.superview == container && view.window == nil);
    run_main_loop_for(0.1);
    start = host->presented_frame_count();
    const int ticks_out = ticks;
    run_main_loop_for(1.0);
    const auto out_of_window = host->presented_frame_count() - start;
    const int ticked_out = ticks - ticks_out;

    [window.contentView addSubview:container];
    run_main_loop_for(0.1);
    start = host->presented_frame_count();
    run_main_loop_for(kSeconds);
    const auto back = host->presented_frame_count() - start;
    std::printf("animating %.1f s: %zu present(s); out of the window 1 s: %zu present(s), "
                "%d tick(s); back in it %.1f s: %zu present(s)\n",
                kSeconds, animating, out_of_window, ticked_out, kSeconds, back);
    CHECK(static_cast<int>(animating) >= floor);  // control: it animates
    CHECK(out_of_window == 0);
    CHECK(ticked_out == 0);
    CHECK(static_cast<int>(back) >= floor);

    clock->unsubscribe(id);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(the_frame_clock_is_cleared_on_detach_and_restored_on_attach) {
    Counter root;
    Editor editor;
    if (!editor.open(root)) return;
    run_main_loop_for(0.1);
    FrameClock* clock = root.frame_clock();
    CHECK(clock != nullptr);
    int ticks = 0;
    if (clock) subscribe_dirtying(*clock, root, ticks);
    root.request_repaint();
    run_main_loop_for(0.1);

    editor.host->detach();
    CHECK(root.frame_clock() == nullptr);
    const int ticks_at_detach = ticks;
    run_main_loop_for(0.2);
    std::printf("detached: %d tick(s) after detach\n", ticks - ticks_at_detach);
    CHECK(ticks == ticks_at_detach);  // a detached editor is not ticked

    editor.host->attach_to_parent((__bridge void*)editor.window.contentView);
    CHECK(root.frame_clock() == clock);
    editor.host.reset();
    CHECK(root.frame_clock() == nullptr);  // and cleared when the host goes
    [editor.window close];
}

} // namespace

int main(int argc, char** argv) {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all(argc, argv);
    }
}
