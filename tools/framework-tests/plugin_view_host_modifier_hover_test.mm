// The macOS plug-in view host reports what the portable dispatcher cannot see
// on its own: a modifier key going down or up with no other key
// (-flagsChanged:), and the frame that slid content under a pointer that did
// not move (-refreshHoverCursor, the host's per-frame cursor pass). Events are
// synthesized and delivered straight to the host view; the window is never
// ordered in.

#include "framework_test.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <memory>
#include <vector>

namespace {

using namespace vellum::view;

class ModifierSpy : public View {
public:
    void on_modifier_keys_changed(Modifiers m) override { seen.push_back(m); }
    std::vector<Modifiers> seen;
};

class Row : public View {
public:
    void on_mouse_enter() override { ++enters; }
    int enters = 0;
};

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

NSEvent* moved_at(NSWindow* window, NSView* view, CGFloat x, CGFloat y_from_top) {
    const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
    const NSPoint in_window = [view convertPoint:in_view toView:nil];
    return [NSEvent mouseEventWithType:NSEventTypeMouseMoved
                              location:in_window
                         modifierFlags:0
                             timestamp:0
                          windowNumber:window.windowNumber
                               context:nil
                           eventNumber:0
                            clickCount:0
                              pressure:0];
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
    knob->set_bounds({0, 0, 100, 100});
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

FRAMEWORK_TEST(host_frame_pass_moves_hover_to_content_now_under_a_still_pointer) {
    [NSApplication sharedApplication];
    View root;
    auto sv = std::make_unique<ScrollView>();
    auto* scroll = sv.get();
    std::vector<Row*> rows;
    for (int i = 0; i < 10; ++i) {
        auto row = std::make_unique<Row>();
        row->set_bounds({0, static_cast<float>(i * 20), 200, 20});
        rows.push_back(row.get());
        scroll->add_child(std::move(row));
    }
    root.add_child(std::move(sv));

    PluginViewHost::Options options;
    options.size = {200, 100};
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host)
        return;
    root.set_bounds({0, 0, 200, 100});
    scroll->set_bounds({0, 0, 200, 100});
    scroll->set_content_size({200, 200});
    NSView* host_view = (__bridge NSView*)host->native_handle();
    NSWindow* window = offscreen_window(host_view);
    CHECK(!window.visible);

    [host_view mouseMoved:moved_at(window, host_view, 50, 30)];
    CHECK(rows[1]->is_hovered());

    scroll->set_scroll(0, 40); // row 3 is now under the still pointer
    CHECK([host_view respondsToSelector:@selector(refreshHoverCursor)]);
    [host_view performSelector:@selector(refreshHoverCursor)];
    CHECK(rows[3]->is_hovered());
    CHECK(rows[3]->enters == 1);
    CHECK(!rows[1]->is_hovered());

    window.contentView = [[NSView alloc] initWithFrame:NSZeroRect];
    root.set_plugin_view_host(nullptr);
    host.reset();
}

} // namespace

int main() {
    return framework_test::run_all();
}
