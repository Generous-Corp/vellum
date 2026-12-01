// The macOS plug-in view host reports a modifier key going down or up with no
// other key (-flagsChanged:) to the views that need it. Events are synthesized
// and delivered straight to the host view; the window is never ordered in.

#include "framework_test.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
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

} // namespace

int main() {
    return framework_test::run_all();
}
