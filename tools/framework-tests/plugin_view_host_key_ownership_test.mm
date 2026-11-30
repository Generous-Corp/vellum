// A plug-in editor shares the keyboard with its DAW. With nothing in the editor
// that needs keys, it must not be the window's first responder and every key
// must reach the host untouched (Musical Typing, transport). While a text field
// holds focus the editor takes the keyboard and keeps the typed keys.
//
// The window is created but never ordered in. Keys are delivered the way
// AppKit delivers them: -performKeyEquivalent: to the view hierarchy first,
// then -keyDown: / -keyUp: to the window's first responder.

#include "framework_test.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <objc/message.h>

#include <memory>

// Stands in for the DAW's container view: it records the keys that reach it.
@interface KeyRecordingHost : NSView
@property(nonatomic) int downs;
@property(nonatomic) int ups;
@property(nonatomic) int equivalents;
@end

@implementation KeyRecordingHost
- (BOOL)acceptsFirstResponder { return YES; }
- (void)keyDown:(NSEvent*)event { ++_downs; }
- (void)keyUp:(NSEvent*)event { ++_ups; }
- (BOOL)performKeyEquivalent:(NSEvent*)event { ++_equivalents; return NO; }
@end

namespace {

using namespace vellum::view;

// A control that answers every key it is offered, as a focused knob with a
// keyboard shortcut would.
struct KeyEatingKnob final : View {
    bool on_key_event(const KeyEvent&) override { return true; }
};

struct Fixture {
    NSWindow* window = nil;
    KeyRecordingHost* daw = nil;
    NSView* editor_view = nil;
    View root;
    View* knob = nullptr;
    TextEditor* field = nullptr;
    std::unique_ptr<PluginViewHost> host;

    bool open() {
        window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 400, 300)
                                             styleMask:NSWindowStyleMaskBorderless
                                               backing:NSBackingStoreBuffered
                                                 defer:YES];
        daw = [[KeyRecordingHost alloc] initWithFrame:NSMakeRect(0, 0, 400, 300)];
        window.contentView = daw;
        auto k = std::make_unique<KeyEatingKnob>();
        knob = k.get();
        knob->set_focusable(true);
        knob->set_bounds({0, 0, 100, 100});
        root.add_child(std::move(k));
        auto f = std::make_unique<TextEditor>();
        field = f.get();
        field->set_bounds({200, 0, 150, 40});
        root.add_child(std::move(f));
        root.set_bounds({0, 0, 400, 300});
        PluginViewHost::Options options;
        options.size = {400, 300};
        host = PluginViewHost::create(root, options);
        if (!host)
            return false;
        host->attach_to_parent((__bridge void*)daw);
        editor_view = (__bridge NSView*)host->native_handle();
        [window makeFirstResponder:daw];
        return editor_view != nil && editor_view.superview == daw;
    }

    void sync() {
        reinterpret_cast<void (*)(id, SEL)>(objc_msgSend)(editor_view, sel_registerName("syncKeyFocus"));
    }

    NSEvent* key(NSEventType type, NSString* chars, unsigned short code, NSEventModifierFlags flags = 0) {
        return [NSEvent keyEventWithType:type
                                location:NSZeroPoint
                           modifierFlags:flags
                               timestamp:1.0
                            windowNumber:window.windowNumber
                                 context:nil
                              characters:chars
             charactersIgnoringModifiers:chars
                               isARepeat:NO
                                 keyCode:code];
    }

    NSEvent* mouse(NSEventType type, CGFloat x, CGFloat y_from_top) {
        const NSPoint in_view = NSMakePoint(x, editor_view.bounds.size.height - y_from_top);
        return [NSEvent mouseEventWithType:type
                                  location:[editor_view convertPoint:in_view toView:nil]
                             modifierFlags:0
                                 timestamp:1.0
                              windowNumber:window.windowNumber
                                   context:nil
                               eventNumber:0
                                clickCount:1
                                  pressure:1];
    }

    // One key press as AppKit delivers it.
    void press(NSString* chars, unsigned short code, NSEventModifierFlags flags = 0) {
        NSEvent* down = key(NSEventTypeKeyDown, chars, code, flags);
        bool taken = false;
        for (NSView* v = window.contentView; v != nil && !taken;) {
            taken = [v performKeyEquivalent:down];
            v = v.subviews.firstObject;
        }
        if (!taken)
            [window.firstResponder keyDown:down];
        [window.firstResponder keyUp:key(NSEventTypeKeyUp, chars, code, flags)];
    }
};

FRAMEWORK_TEST(plain_keys_reach_the_host_while_no_text_field_has_focus) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Fixture f;
        CHECK(f.open());
        if (!f.editor_view)
            return;

        // A click on a control that takes no text moves the editor's focus
        // slot but must not move the keyboard.
        [f.editor_view mouseDown:f.mouse(NSEventTypeLeftMouseDown, 50, 50)];
        [f.editor_view mouseUp:f.mouse(NSEventTypeLeftMouseUp, 50, 50)];
        CHECK(focused_input_under_root(f.root) == nullptr || !focused_input_under_root(f.root)->accepts_text_input());
        CHECK(![f.editor_view acceptsFirstResponder]);
        CHECK(f.window.firstResponder == f.daw);

        f.press(@"a", 0);
        CHECK(f.daw.downs == 1);
        CHECK(f.daw.ups == 1);

        // Direct delivery to the editor view forwards up the chain as well.
        [f.editor_view keyDown:f.key(NSEventTypeKeyDown, @"s", 1)];
        [f.editor_view keyUp:f.key(NSEventTypeKeyUp, @"s", 1)];
        CHECK(f.daw.downs == 2);
        CHECK(f.daw.ups == 2);

        // A focused knob (not text) does not take plain keys either.
        transfer_input_focus(f.root, f.knob);
        f.sync();
        CHECK(![f.editor_view acceptsFirstResponder]);
        CHECK(![f.editor_view performKeyEquivalent:f.key(NSEventTypeKeyDown, @"d", 2)]);
        CHECK(![f.editor_view performKeyEquivalent:f.key(NSEventTypeKeyDown, @"z", 6, NSEventModifierFlagCommand)]);
        f.press(@"d", 2);
        CHECK(f.daw.downs == 3);
        CHECK(f.window.firstResponder == f.daw);
    }
}

FRAMEWORK_TEST(a_focused_text_field_keeps_its_keys_and_returns_the_keyboard) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Fixture f;
        CHECK(f.open());
        if (!f.editor_view)
            return;

        transfer_input_focus(f.root, f.field);
        f.sync();
        CHECK([f.editor_view acceptsFirstResponder]);
        CHECK(f.window.firstResponder == f.editor_view);

        f.press(@"a", 0);
        CHECK(f.field->text() == "a");
        CHECK(f.daw.downs == 0);

        // A Command chord a text field does not own still belongs to the host.
        f.press(@"q", 12, NSEventModifierFlagCommand);
        CHECK(f.daw.downs == 1);
        // Forwarding the chord must not cost the field its focus or the editor
        // its first-responder status: typing carries on afterwards.
        CHECK(focused_input_under_root(f.root) == f.field);
        CHECK(f.window.firstResponder == f.editor_view);
        f.press(@"c", 8);
        CHECK(f.field->text() == "ac");
        CHECK(f.daw.downs == 1);

        // Leaving the field hands the keyboard back into the host's own chain.
        transfer_input_focus(f.root, nullptr);
        f.sync();
        CHECK(f.window.firstResponder == f.daw);
        const int before = f.daw.downs;
        f.press(@"b", 11);
        CHECK(f.daw.downs == before + 1);
        CHECK(f.field->text() == "ac");
    }
}

} // namespace

int main() {
    return framework_test::run_all();
}
