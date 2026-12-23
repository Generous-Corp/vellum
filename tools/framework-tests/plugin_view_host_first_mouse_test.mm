// A plug-in editor is an instrument surface: a press on one of its controls
// while the editor's window is not key (the user was just in the DAW's track
// list, or in another app) must reach the control, not only bring the window
// forward. AppKit delivers that first press only to a view that accepts first
// mouse, so the plug-in host's view does, under either keyboard policy (a DAW
// plug-in host shares the keyboard, a standalone app's editor owns it). The
// window host's own view keeps AppKit's default, and is the control.
//
// The editor attaches into a borderless window that is never ordered in.

#include "framework_test.hpp"
#include "test_layout.hpp"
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

class Surface : public View {
public:
    void paint(vellum::canvas::Canvas&) override {}
};

NSEvent* press_in(NSWindow* window) {
    return [NSEvent mouseEventWithType:NSEventTypeLeftMouseDown
                              location:NSMakePoint(20, 20)
                         modifierFlags:0
                             timestamp:[[NSProcessInfo processInfo] systemUptime]
                          windowNumber:window.windowNumber
                               context:nil
                           eventNumber:0
                            clickCount:1
                              pressure:1.0];
}

NSWindow* hidden_window() {
    // Never ordered in: nothing reaches the screen, and it is never key.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 120, 80)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    return window;
}

void check_first_mouse(PluginViewHost::Options::Keyboard keyboard, const char* name) {
    Surface root;
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    options.keyboard = keyboard;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    if (host == nullptr || host->gpu_surface() == nullptr) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    NSView* view = (__bridge NSView*)host->native_handle();
    CHECK(view != nil);
    CHECK(!window.isKeyWindow);
    const BOOL accepts = [view acceptsFirstMouse:press_in(window)];
    std::printf("%s host view %s: acceptsFirstMouse %s\n", name,
                NSStringFromClass([view class]).UTF8String, accepts ? "YES" : "NO");
    CHECK(accepts);
    host->detach();
    host.reset();
    [window close];
}

FRAMEWORK_TEST(a_plugin_host_view_takes_the_first_press_in_a_non_key_window) {
    check_first_mouse(PluginViewHost::Options::Keyboard::shared_with_host, "shared-keyboard");
}

FRAMEWORK_TEST(a_standalone_editor_host_view_takes_the_first_press_in_a_non_key_window) {
    check_first_mouse(PluginViewHost::Options::Keyboard::owned, "owned-keyboard");
}

FRAMEWORK_TEST(the_view_the_host_classes_derive_from_keeps_the_appkit_default) {
    // Control: the same question asked of the view class both host classes
    // derive from answers AppKit's default, so a YES above is the host's own
    // answer.
    Surface root;
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    if (host == nullptr || host->gpu_surface() == nullptr) return;
    NSWindow* window = hidden_window();
    Class base = [[(__bridge NSView*)host->native_handle() class] superclass];
    NSView* view = [[base alloc] initWithFrame:NSMakeRect(0, 0, 120, 80)];
    [window.contentView addSubview:view];
    const BOOL accepts = [view acceptsFirstMouse:press_in(window)];
    std::printf("%s: acceptsFirstMouse %s\n", NSStringFromClass(base).UTF8String,
                accepts ? "YES" : "NO");
    CHECK(!accepts);
    [view removeFromSuperview];
    host.reset();
    [window close];
}

// A control that counts the presses and keys it receives.
class Counter : public View {
public:
    int presses = 0;
    int keys = 0;
    void on_mouse_down(vellum::view::Point) override { ++presses; }
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down) ++keys;
        return true;
    }
    void paint(vellum::canvas::Canvas&) override {}
};

// The input routing the CPU-painted hosts are tested with elsewhere, on a
// GPU host: a click reaches the control under it, and once that control holds
// focus a key reaches it too.
FRAMEWORK_TEST(a_gpu_host_routes_a_click_and_a_key_to_the_control) {
    View root;
    auto owned = std::make_unique<Counter>();
    Counter* control = owned.get();
    control->set_focusable(true);
    framework_test::place(*control, {0, 0, 120, 80});
    root.add_child(std::move(owned));
    root.set_bounds({0, 0, 120, 80});
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    options.keyboard = PluginViewHost::Options::Keyboard::owned;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    if (host == nullptr || host->gpu_surface() == nullptr) return;
    NSWindow* window = hidden_window();
    host->attach_to_parent((__bridge void*)window.contentView);
    NSView* view = (__bridge NSView*)host->native_handle();
    const NSPoint at = [view convertPoint:NSMakePoint(20, 20) toView:nil];
    auto mouse = [&](NSEventType type) {
        return [NSEvent mouseEventWithType:type location:at modifierFlags:0
                                 timestamp:[[NSProcessInfo processInfo] systemUptime]
                              windowNumber:window.windowNumber context:nil eventNumber:0
                                clickCount:1 pressure:1.0];
    };
    [view mouseDown:mouse(NSEventTypeLeftMouseDown)];
    [view mouseUp:mouse(NSEventTypeLeftMouseUp)];
    CHECK(control->presses == 1);
    [window makeFirstResponder:view];
    NSEvent* key = [NSEvent keyEventWithType:NSEventTypeKeyDown location:NSZeroPoint
                               modifierFlags:0 timestamp:1.0
                                windowNumber:window.windowNumber context:nil
                                  characters:@"a" charactersIgnoringModifiers:@"a"
                                   isARepeat:NO keyCode:0];
    [view keyDown:key];
    std::printf("gpu host: presses %d keys %d\n", control->presses, control->keys);
    CHECK(control->keys == 1);
    host->detach();
    host.reset();
    [window close];
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all();
    }
}
