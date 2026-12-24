// A plug-in editor's wheel event says whether its deltas are wheel lines or
// points. A classic mouse wheel reports line counts (one tick = 1) and a
// trackpad reports points; a view that sizes its scroll step from the delta
// alone scrolls a list by a fraction of a row per tick. Positive deltas scroll
// right and down, as in Chromium. The macOS host reads
// NSEvent.hasPreciseScrollingDeltas into MouseEvent::scroll_precise. Real line
// and pixel scroll events are built as CGEvents and handed straight to the
// host view's -scrollWheel:; the window is never ordered in.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/state/store.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/script_engine.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widget_bridge.hpp>
#include <vellum/view/window_host.hpp>

#import <AppKit/AppKit.h>

#include <cmath>
#include <memory>

namespace {

using namespace vellum::view;

struct WheelProbe {
    int calls = 0;
    bool precise = false;
    float dx = 0.0f;
    float dy = 0.0f;
    bool event_built = false;
    bool event_precise = false;
    float event_dx = 0.0f;
    float event_dy = 0.0f;
};

NSEvent* scroll_event(NSWindow* window, NSView* view, bool lines, int up = 1, int left = 2) {
    const NSRect in_window = [view convertRect:view.bounds toView:nil];
    const NSPoint centre = NSMakePoint(NSMidX(in_window), NSMidY(in_window));
    const NSRect on_screen = [window convertRectToScreen:NSMakeRect(centre.x, centre.y, 0, 0)];
    const CGFloat primary_height = NSScreen.screens.firstObject.frame.size.height;
    CGEventRef cg = CGEventCreateScrollWheelEvent2(
        nullptr, lines ? kCGScrollEventUnitLine : kCGScrollEventUnitPixel, 2, up, left, 0);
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
        probe.event_dx = static_cast<float>(event.scrollingDeltaX);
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
        probe.dx = me.scroll_delta_x;
        probe.dy = me.scroll_delta_y;
    };
    root.add_child(std::move(child_owned));
    scroll(root, *child, lines, probe);
    return probe;
}

// The event moves the content 2 to the right and 1 down, so the view goes left
// and up.
void check_direction(const WheelProbe& probe) {
    CHECK(probe.event_dx > 0.0f);
    CHECK(probe.dx == -probe.event_dx);
    CHECK(probe.dy == probe.event_dy);
    CHECK(probe.dy < 0.0f);
}

FRAMEWORK_TEST(plug_in_host_marks_a_classic_wheel_tick_as_line_based) {
    const auto probe = deliver(/*lines=*/true);
    // Control: the synthetic event really is a line event.
    CHECK(probe.event_built);
    CHECK(!probe.event_precise);
    CHECK(probe.calls == 1);
    CHECK(!probe.precise);
    CHECK(probe.dy != 0.0f);
    check_direction(probe);
}

FRAMEWORK_TEST(plug_in_host_marks_trackpad_style_scrolling_as_precise) {
    const auto probe = deliver(/*lines=*/false);
    CHECK(probe.event_built);
    CHECK(probe.event_precise);
    CHECK(probe.calls == 1);
    CHECK(probe.precise);
    check_direction(probe);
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
        bridge.load_script("createPanel('w', ''); var calls = 0, dx = 0, dy = 0, mode = -1;"
                           "on('w', 'wheel', function(e) {"
                           "  ++calls; dx = e.deltaX; dy = e.deltaY; mode = e.deltaMode; });"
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
        CHECK(probe.event_dx > 0.0f);
        CHECK(std::abs(number("dx") + probe.event_dx * (lines ? 40.0 : 1.0)) < 0.001);
    }
}

// Fingers that move to the left pull the content along, so the list scrolls to
// the right.
void check_list_direction(NSWindow* window, NSView* view, const ScrollView& list) {
    CHECK(window != nil && view != nil);
    if (window == nil || view == nil) return;
    CHECK(!window.visible);
    CHECK(list.scroll_x() == 0.0f);
    [view scrollWheel:scroll_event(window, view, /*lines=*/false, 0, -30)];
    CHECK(list.scroll_x() == 30.0f);
    [view scrollWheel:scroll_event(window, view, /*lines=*/false, 0, 10)];
    CHECK(list.scroll_x() == 20.0f);
}

struct ListScene {
    View root;
    ScrollView* list = nullptr;
    ListScene() {
        root.set_bounds({0, 0, 240, 160});
        auto owned = std::make_unique<ScrollView>();
        list = owned.get();
        list->set_direction(ScrollView::Direction::horizontal);
        list->set_content_size({2000, 160});
        framework_test::place(*list, {0, 0, 240, 160});
        root.add_child(std::move(owned));
    }
};

FRAMEWORK_TEST(a_list_in_an_editor_scrolls_with_the_fingers) {
    [NSApplication sharedApplication];
    ListScene scene;
    PluginViewHost::Options options;
    options.size = {240, 160};
    options.use_gpu = false;
    auto host = PluginViewHost::create(scene.root, options);
    CHECK(host != nullptr);
    if (!host) return;
    NSView* view = (__bridge NSView*)host->native_handle();
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(80, 80, 240, 160)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:YES];
    window.releasedWhenClosed = NO;
    window.contentView = view;
    check_list_direction(window, view, *scene.list);
    window.contentView = [[NSView alloc] initWithFrame:NSZeroRect];
}

FRAMEWORK_TEST(a_list_in_a_window_scrolls_with_the_fingers) {
    [NSApplication sharedApplication];
    ListScene scene;
    WindowOptions options;
    options.width = 240;
    options.height = 160;
    options.initially_hidden = true;
    auto host = WindowHost::create(scene.root, options);
    CHECK(host != nullptr);
    if (!host) return;
    check_list_direction((__bridge NSWindow*)host->native_window_handle(),
                         (__bridge NSView*)host->native_content_view_handle(), *scene.list);
}

} // namespace

int main() {
    return framework_test::run_all();
}
