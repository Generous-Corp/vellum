// The macOS plug-in view host reports a modifier key going down or up with no
// other key (-flagsChanged:) to the views that need it. Events are synthesized
// and delivered straight to the host view; the window is never ordered in.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <memory>
#include <string>
#include <vector>

namespace {

using namespace vellum::view;

class ModifierSpy : public View {
public:
    void on_modifier_keys_changed(Modifiers m) override {
        seen.push_back(m);
        log.push_back("modifiers:" + std::to_string(m));
    }
    void on_mouse_event(const MouseEvent& e) override {
        if (e.phase == MousePhase::drag)
            log.push_back("drag:" + std::to_string(e.modifiers));
    }
    std::vector<Modifiers> seen;
    std::vector<std::string> log;
};

NSEvent* mouse_at(NSEventType type, NSView* view, CGFloat x, CGFloat y_from_top,
                  NSEventModifierFlags flags) {
    const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
    const NSPoint in_window = [view convertPoint:in_view toView:nil];
    return [NSEvent mouseEventWithType:type
                              location:in_window
                         modifierFlags:flags
                             timestamp:0
                          windowNumber:view.window.windowNumber
                               context:nil
                           eventNumber:0
                            clickCount:1
                              pressure:1];
}

NSWindow* offscreen_window(NSView* content) {
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 200, 100)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:YES];
    window.releasedWhenClosed = NO;
    window.contentView = content;
    window.acceptsMouseMovedEvents = YES;
    return window;
}

NSEvent* flags_changed(NSWindow* window, NSEventModifierFlags flags) {
    return [NSEvent keyEventWithType:NSEventTypeFlagsChanged
                            location:NSZeroPoint
                       modifierFlags:flags
                           timestamp:0
                        windowNumber:window.windowNumber
                             context:nil
                          characters:@""
         charactersIgnoringModifiers:@""
                           isARepeat:NO
                             keyCode:56]; // left Shift
}

FRAMEWORK_TEST(host_reports_shift_pressed_mid_drag_to_the_captured_view) {
    [NSApplication sharedApplication];
    View root;
    auto spy_owned = std::make_unique<ModifierSpy>();
    auto* knob = spy_owned.get();
    root.add_child(std::move(spy_owned));

    PluginViewHost::Options options;
    options.size = {200, 100};
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host)
        return;
    root.set_bounds({0, 0, 200, 100});
    framework_test::place(*knob, {0, 0, 100, 100});
    NSView* host_view = (__bridge NSView*)host->native_handle();
    NSWindow* window = offscreen_window(host_view);
    CHECK(!window.visible);

    CHECK(deliver_mouse_down(root, knob, {50, 50}, 0));
    [host_view flagsChanged:flags_changed(window, NSEventModifierFlagShift)];
    CHECK(knob->seen.size() == 1);
    CHECK(!knob->seen.empty() && (knob->seen[0] & kModShift) != 0);

    [host_view flagsChanged:flags_changed(window, 0)];
    CHECK(knob->seen.size() == 2);
    CHECK(knob->seen.size() == 2 && knob->seen[1] == 0);

    window.contentView = [[NSView alloc] initWithFrame:NSZeroRect];
    root.set_plugin_view_host(nullptr);
    host.reset();
}

struct HostFixture {
    View root;
    ModifierSpy* knob = nullptr;
    std::unique_ptr<PluginViewHost> host;
    NSView* view = nil;
    NSWindow* window = nil;

    bool open() {
        [NSApplication sharedApplication];
        auto owned = std::make_unique<ModifierSpy>();
        knob = owned.get();
        root.add_child(std::move(owned));
        PluginViewHost::Options options;
        options.size = {200, 100};
        host = PluginViewHost::create(root, options);
        if (!host)
            return false;
        root.set_bounds({0, 0, 200, 100});
        framework_test::place(*knob, {0, 0, 100, 100});
        view = (__bridge NSView*)host->native_handle();
        window = offscreen_window(view);
        return view != nil && !window.visible;
    }
    ~HostFixture() {
        if (window)
            window.contentView = [[NSView alloc] initWithFrame:NSZeroRect];
        root.set_plugin_view_host(nullptr);
        host.reset();
    }
};

FRAMEWORK_TEST(host_release_after_the_pressed_view_left_still_ends_the_press) {
    HostFixture f;
    CHECK(f.open());
    if (!f.host)
        return;
    [f.view mouseDown:mouse_at(NSEventTypeLeftMouseDown, f.view, 50, 50, 0)];
    auto removed = f.root.remove_child(f.knob);
    [f.view mouseUp:mouse_at(NSEventTypeLeftMouseUp, f.view, 50, 50, 0)];
    f.root.add_child(std::move(removed));

    CHECK(!f.root.simulate_modifier_keys(kModShift));
    CHECK(f.knob->seen.empty());
}

FRAMEWORK_TEST(host_delivers_queued_drag_motion_before_a_modifier_change) {
    HostFixture f;
    CHECK(f.open());
    if (!f.host)
        return;
    [f.view setValue:@YES forKey:@"coalescePointerInput"];
    [f.view mouseDown:mouse_at(NSEventTypeLeftMouseDown, f.view, 50, 50, 0)];
    // A drag sample with no modifier is held for the next frame; Shift then
    // goes down before that frame.
    [f.view mouseDragged:mouse_at(NSEventTypeLeftMouseDragged, f.view, 60, 50, 0)];
    [f.view flagsChanged:flags_changed(f.window, NSEventModifierFlagShift)];
    [f.view mouseUp:mouse_at(NSEventTypeLeftMouseUp, f.view, 60, 50, NSEventModifierFlagShift)];

    // The drag that happened before Shift is delivered before the change, so
    // it cannot undo the drag mode Shift selected.
    const std::vector<std::string> expected{"drag:0", "modifiers:1"};
    CHECK(f.knob->log.size() >= 2);
    CHECK(f.knob->log.size() >= 2 && f.knob->log[0] == expected[0]);
    CHECK(f.knob->log.size() >= 2 && f.knob->log[1] == expected[1]);
}

} // namespace

int main() {
    return framework_test::run_all();
}
