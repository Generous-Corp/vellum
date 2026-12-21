// AppKit initializes NSTextInputContext the first time a view in a visible
// window becomes first responder, or hands AppKit an input context, which a
// view is asked for when it leaves its window. That soft-links WritingToolsUI
// and several hundred more system frameworks, about 24 MB resident, into a
// host that may never type. Opening a plug-in editor, clicking a knob in it and
// closing it must load none of them.
//
// This is its own executable so the case always starts in a fresh process:
// any earlier case that types into a text field leaves the frameworks loaded
// for the rest of the process. The window is ordered in off every screen, the
// way a host shows an editor, and nothing in it takes first responder: AppKit
// loads the frameworks for a first-responder view in any visible window,
// whoever put it there.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <mach-o/dyld.h>

#include <cstdint>
#include <cstring>
#include <memory>
#include <set>
#include <string_view>

// A borderless window that never becomes key or main, as a host's editor
// window shown off screen.
@interface NoKeyWindow : NSWindow
@end

@implementation NoKeyWindow
- (BOOL)canBecomeKeyWindow { return NO; }
- (BOOL)canBecomeMainWindow { return NO; }
@end

namespace {

using namespace vellum::view;

// A knob that counts the presses that reach it.
struct PressCountingKnob final : View {
    int presses = 0;
    bool wants_mouse_input() const override { return true; }
    void on_mouse_down(vellum::view::Point) override { ++presses; }
};

// Whether any loaded image's path contains `name`.
bool image_loaded(const char* name) {
    for (uint32_t i = 0, n = _dyld_image_count(); i < n; ++i) {
        const char* path = _dyld_get_image_name(i);
        if (path && std::strstr(path, name))
            return true;
    }
    return false;
}

std::set<std::string> text_input_framework_images() {
    std::set<std::string> images;
    for (uint32_t i = 0, n = _dyld_image_count(); i < n; ++i) {
        const char* name = _dyld_get_image_name(i);
        if (!name)
            continue;
        const std::string_view path(name);
        const auto end = path.rfind(".framework/");
        if (end == std::string_view::npos)
            continue;
        const auto separator = path.rfind('/', end);
        const auto start = separator == std::string_view::npos ? 0 : separator + 1;
        const auto framework = path.substr(start, end - start);
        if (framework.starts_with("TextInput") || framework.starts_with("RemoteTextInput") ||
            framework.starts_with("WritingTools"))
            images.emplace(path);
    }
    return images;
}

void check_no_new_text_input_frameworks(const std::set<std::string>& before) {
    for (const auto& path : text_input_framework_images()) {
        const bool already_loaded = before.contains(path);
        if (!already_loaded)
            std::fprintf(stderr, "  loaded text-input framework image: %s\n", path.c_str());
        CHECK(already_loaded);
    }
}

void pump_run_loop() {
    [[NSRunLoop mainRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.2]];
}

FRAMEWORK_TEST(opening_clicking_and_closing_an_editor_load_no_text_input_frameworks) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        CHECK(!image_loaded("WritingToolsUI"));
        const auto images_before = text_input_framework_images();
        NSWindow* window = [[NoKeyWindow alloc] initWithContentRect:NSMakeRect(-30000, -30000, 400, 300)
                                                          styleMask:NSWindowStyleMaskBorderless
                                                            backing:NSBackingStoreBuffered
                                                              defer:NO];
        [window setReleasedWhenClosed:NO];
        NSView* container = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 400, 300)];
        window.contentView = container;
        View root;
        auto knob = std::make_unique<PressCountingKnob>();
        PressCountingKnob* knob_view = knob.get();
        knob->set_focusable(true);
        framework_test::place(*knob, {0, 0, 100, 100});
        root.add_child(std::move(knob));
        auto field = std::make_unique<TextEditor>();
        framework_test::place(*field, {200, 0, 150, 40});
        root.add_child(std::move(field));
        root.set_bounds({0, 0, 400, 300});
        PluginViewHost::Options options;
        options.size = {400, 300};
        options.keyboard = PluginViewHost::Options::Keyboard::shared_with_host;
        auto host = PluginViewHost::create(root, options);
        CHECK(host != nullptr);
        if (!host)
            return;
        host->attach_to_parent((__bridge void*)container);
        NSView* editor = (__bridge NSView*)host->native_handle();
        CHECK(editor != nil);
        if (!editor)
            return;
        [window orderFrontRegardless];
        [window setFrameOrigin:NSMakePoint(-30000, -30000)];
        pump_run_loop();
        // The checks below mean nothing unless the editor is really in a
        // visible window.
        CHECK(editor.superview == container);
        CHECK(editor.window == window);
        CHECK(window.isVisible);
        CHECK(!image_loaded("WritingToolsUI"));

        const NSPoint knob_point = [editor convertPoint:NSMakePoint(50, editor.bounds.size.height - 50) toView:nil];
        for (const NSEventType type : {NSEventTypeLeftMouseDown, NSEventTypeLeftMouseUp}) {
            NSEvent* event = [NSEvent mouseEventWithType:type
                                                location:knob_point
                                           modifierFlags:0
                                               timestamp:1.0
                                            windowNumber:window.windowNumber
                                                 context:nil
                                             eventNumber:0
                                              clickCount:1
                                                pressure:1];
            if (type == NSEventTypeLeftMouseDown)
                [editor mouseDown:event];
            else
                [editor mouseUp:event];
        }
        pump_run_loop();
        CHECK(knob_view->presses == 1);
        CHECK(!image_loaded("WritingToolsUI"));

        host.reset();
        pump_run_loop();
        CHECK(!image_loaded("WritingToolsUI"));
        check_no_new_text_input_frameworks(images_before);
        [window orderOut:nil];
    }
}

} // namespace

int main(int argc, char** argv) {
    return framework_test::run_all(argc, argv);
}
