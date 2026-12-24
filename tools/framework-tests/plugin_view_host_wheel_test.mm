// A plug-in editor's wheel event says whether its deltas are wheel lines or
// points. A classic mouse wheel reports line counts (one tick = 1) and a
// trackpad reports points; a view that sizes its scroll step from the delta
// alone scrolls a list by a fraction of a row per tick. The macOS host reads
// NSEvent.hasPreciseScrollingDeltas into MouseEvent::scroll_precise. Real line
// and pixel scroll events are built as CGEvents and handed straight to the
// host view's -scrollWheel:; the window is never ordered in.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/state/store.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/script_engine.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widget_bridge.hpp>

#import <AppKit/AppKit.h>

#include <cmath>
#include <memory>

namespace {

using namespace vellum::view;

struct WheelProbe {
    int calls = 0;
    bool precise = false;
    float dy = 0.0f;
    bool event_built = false;
    bool event_precise = false;
    float event_dy = 0.0f;
};

NSEvent* scroll_event(NSWindow* window, NSView* view, bool lines) {
    const NSRect in_window = [view convertRect:view.bounds toView:nil];
    const NSPoint centre = NSMakePoint(NSMidX(in_window), NSMidY(in_window));
    const NSRect on_screen = [window convertRectToScreen:NSMakeRect(centre.x, centre.y, 0, 0)];
    const CGFloat primary_height = NSScreen.screens.firstObject.frame.size.height;
    CGEventRef cg = CGEventCreateScrollWheelEvent2(
        nullptr, lines ? kCGScrollEventUnitLine : kCGScrollEventUnitPixel, 1, 1, 0, 0);
    if (!cg)
        return nil;
    CGEventSetLocation(cg, CGPointMake(on_screen.origin.x, primary_height - on_screen.origin.y));
    NSEvent* event = [NSEvent eventWithCGEvent:cg];
    CFRelease(cg);
    return event;
}

// Sends one real scroll event to an editor that shows `root`.
void scroll(View& root, View& child, bool lines, WheelProbe& probe) {
    PluginViewHost::Options options;
    options.size = {240, 160};
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host)
        return;
    root.set_bounds({0, 0, 240, 160});
    framework_test::place(child, {0, 0, 240, 160});

    NSView* host_view = (__bridge NSView*)host->native_handle();
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(80, 80, 240, 160)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:YES];
    window.releasedWhenClosed = NO;
    window.contentView = host_view;
    CHECK(!window.visible);

    NSEvent* event = scroll_event(window, host_view, lines);
    if (event != nil) {
        probe.event_built = true;
        probe.event_precise = event.hasPreciseScrollingDeltas;
        probe.event_dy = static_cast<float>(-event.scrollingDeltaY);
        [host_view scrollWheel:event];
    }

    window.contentView = [[NSView alloc] initWithFrame:NSZeroRect];
    root.set_plugin_view_host(nullptr);
    host.reset();
}

WheelProbe deliver(bool lines) {
    [NSApplication sharedApplication];
    WheelProbe probe;
    View root;
    auto child_owned = std::make_unique<View>();
    auto* child = child_owned.get();
    child->on_pointer_event = [&probe](const MouseEvent& me) {
        if (!me.is_wheel)
            return;
        ++probe.calls;
        probe.precise = me.scroll_precise;
        probe.dy = me.scroll_delta_y;
    };
    root.add_child(std::move(child_owned));
    scroll(root, *child, lines, probe);
    return probe;
}

FRAMEWORK_TEST(plug_in_host_marks_a_classic_wheel_tick_as_line_based) {
    const auto probe = deliver(/*lines=*/true);
    // Control: the synthetic event really is a line event.
    CHECK(probe.event_built);
    CHECK(!probe.event_precise);
    CHECK(probe.calls == 1);
    CHECK(!probe.precise);
    CHECK(probe.dy != 0.0f);
}

FRAMEWORK_TEST(plug_in_host_marks_trackpad_style_scrolling_as_precise) {
    const auto probe = deliver(/*lines=*/false);
    CHECK(probe.event_built);
    CHECK(probe.event_precise);
    CHECK(probe.calls == 1);
    CHECK(probe.precise);
}

// A script gets pixels, as in a browser: a trackpad's own, and 40 for each line
// of a classic wheel.
FRAMEWORK_TEST(a_script_gets_wheel_deltas_in_pixels) {
    [NSApplication sharedApplication];
    for (const bool lines : {true, false}) {
        View root;
        vellum::state::StateStore store;
        ScriptEngine engine;
        WidgetBridge bridge(engine, root, store);
        bridge.load_script("createPanel('w', ''); var calls = 0, dy = 0, mode = -1;"
                           "on('w', 'wheel', function(e) {"
                           "  ++calls; dy = e.deltaY; mode = e.deltaMode; });"
                           "registerWheel('w');");
        auto* panel = bridge.widget("w");
        CHECK(panel != nullptr);
        if (!panel)
            return;
        WheelProbe probe;
        scroll(root, *panel, lines, probe);
        const auto number = [&](const char* name) {
            return engine.evaluate(name).getWithDefault<double>(-1000.0);
        };
        CHECK(probe.event_built);
        CHECK(probe.event_precise == !lines);
        CHECK(probe.event_dy != 0.0f);
        CHECK(number("calls") == 1);
        CHECK(number("mode") == 0);
        CHECK(std::abs(number("dy") - probe.event_dy * (lines ? 40.0 : 1.0)) < 0.001);
    }
}

} // namespace

int main() {
    return framework_test::run_all();
}
