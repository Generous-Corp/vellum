// A plug-in editor shares the keyboard with its DAW. With nothing in the editor
// that needs keys, it must not be the window's first responder and every key
// must reach the host untouched (Musical Typing, transport). While a text field
// holds focus the editor takes the keyboard and keeps the typed keys.
//
// The window is created but never ordered in, except by the text-input
// frameworks case, which shows it off every screen. Keys are delivered the way
// AppKit delivers them: -performKeyEquivalent: to the view hierarchy first,
// then -keyDown: / -keyUp: to the window's first responder.

#include "framework_test.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <mach-o/dyld.h>
#include <objc/message.h>

#include <cstdint>
#include <cstring>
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

// A borderless window that never becomes key or main, as a host's editor
// window shown off screen.
@interface NoKeyWindow : NSWindow
@end

@implementation NoKeyWindow
- (BOOL)canBecomeKeyWindow { return NO; }
- (BOOL)canBecomeMainWindow { return NO; }
@end

// Counts every change of a window's first responder.
@interface FirstResponderCounter : NSObject
@property(nonatomic) int changes;
@end

@implementation FirstResponderCounter
- (void)observeValueForKeyPath:(NSString*)keyPath
                      ofObject:(id)object
                        change:(NSDictionary*)change
                       context:(void*)context {
    ++_changes;
}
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

    bool open(PluginViewHost::Options::Keyboard keyboard =
                  PluginViewHost::Options::Keyboard::shared_with_host) {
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
        options.keyboard = keyboard;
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

// A click that focuses nothing that takes keys leaves the DAW's keyboard where
// it was: on whichever of the DAW's views held it, not on the editor and not
// on the DAW's container. Moving first responder, or handing AppKit an input
// context, makes it initialize its text-input machinery, which loads hundreds
// of system frameworks into the host process. A click into a text field does
// take the keyboard, with an input context for typing, and leaving the field
// gives the keyboard back to that same view.
FRAMEWORK_TEST(a_click_off_a_text_field_never_moves_the_daws_keyboard) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Fixture f;
        CHECK(f.open());
        if (!f.editor_view)
            return;
        KeyRecordingHost* daw_field = [[KeyRecordingHost alloc] initWithFrame:NSMakeRect(0, 0, 10, 10)];
        [f.daw addSubview:daw_field];
        CHECK([f.window makeFirstResponder:daw_field]);
        FirstResponderCounter* counter = [FirstResponderCounter new];
        [f.window addObserver:counter forKeyPath:@"firstResponder" options:0 context:nullptr];

        [f.editor_view mouseDown:f.mouse(NSEventTypeLeftMouseDown, 50, 50)];
        [f.editor_view mouseUp:f.mouse(NSEventTypeLeftMouseUp, 50, 50)];
        CHECK(f.window.firstResponder == daw_field);
        CHECK(counter.changes == 0);
        // No text field is focused, so the editor offers AppKit no input
        // context either.
        CHECK([f.editor_view inputContext] == nil);
        f.press(@"a", 0);
        CHECK(daw_field.downs == 1);

        // A click into the text field takes the keyboard for the field.
        [f.editor_view mouseDown:f.mouse(NSEventTypeLeftMouseDown, 260, 20)];
        [f.editor_view mouseUp:f.mouse(NSEventTypeLeftMouseUp, 260, 20)];
        CHECK(focused_input_under_root(f.root) == f.field);
        CHECK(f.window.firstResponder == f.editor_view);
        CHECK([f.editor_view inputContext] != nil);
        f.press(@"x", 7);
        CHECK(f.field->text() == "x");
        CHECK(daw_field.downs == 1);

        // Clicking a knob ends the edit and returns the keyboard to the DAW
        // view that had it.
        [f.editor_view mouseDown:f.mouse(NSEventTypeLeftMouseDown, 50, 50)];
        [f.editor_view mouseUp:f.mouse(NSEventTypeLeftMouseUp, 50, 50)];
        CHECK(f.window.firstResponder == daw_field);
        [f.window removeObserver:counter forKeyPath:@"firstResponder"];
    }
}

// Whether any loaded image's path contains `name`.
bool image_loaded(const char* name) {
    for (uint32_t i = 0, n = _dyld_image_count(); i < n; ++i) {
        const char* path = _dyld_get_image_name(i);
        if (path && std::strstr(path, name))
            return true;
    }
    return false;
}

void pump_run_loop() {
    [[NSRunLoop mainRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.2]];
}

// AppKit initializes NSTextInputContext the first time a view in a visible
// window becomes first responder, or hands AppKit an input context, which a
// view is asked for when it leaves its window. That soft-links WritingToolsUI
// and several hundred more system frameworks, about 24 MB resident, into a
// host that may never type. Opening an editor, clicking a knob in it and
// closing it must load none of them.
//
// The window is ordered in off every screen, the way a host shows an editor,
// and nothing in it takes first responder: AppKit loads the frameworks for a
// first responder view in any visible window, whoever put it there. ctest runs
// this case in a process of its own, because a case that types into a field
// leaves them loaded for every case after it.
FRAMEWORK_TEST(opening_clicking_and_closing_an_editor_load_no_text_input_frameworks) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        CHECK(!image_loaded("WritingToolsUI"));
        const uint32_t images_before = _dyld_image_count();
        NSWindow* window = [[NoKeyWindow alloc] initWithContentRect:NSMakeRect(-30000, -30000, 400, 300)
                                                          styleMask:NSWindowStyleMaskBorderless
                                                            backing:NSBackingStoreBuffered
                                                              defer:NO];
        [window setReleasedWhenClosed:NO];
        NSView* container = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 400, 300)];
        window.contentView = container;
        View root;
        auto knob = std::make_unique<KeyEatingKnob>();
        knob->set_focusable(true);
        knob->set_bounds({0, 0, 100, 100});
        root.add_child(std::move(knob));
        auto field = std::make_unique<TextEditor>();
        field->set_bounds({200, 0, 150, 40});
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
        [window orderFrontRegardless];
        [window setFrameOrigin:NSMakePoint(-30000, -30000)];
        pump_run_loop();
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
        CHECK(!image_loaded("WritingToolsUI"));

        host.reset();
        pump_run_loop();
        CHECK(!image_loaded("WritingToolsUI"));
        // The frameworks arrive by the hundred; a stray lazy load or two is not
        // this regression.
        CHECK(_dyld_image_count() < images_before + 50);
        [window orderOut:nil];
    }
}

} // namespace

int main(int argc, char** argv) {
    return framework_test::run_all(argc, argv);
}

// The same bare key in each kind of host: a plug-in host hands it to the DAW and
// never offers it to the root's global hook; a standalone window, which has no
// DAW, keeps it and offers it to the hook. How many times one press reaches the
// hook in an owned host is the window view's own key path (the embedding window
// is what collapses it to one offer per press), so that side checks only that
// the key is offered and stays out of the host's chain.
FRAMEWORK_TEST(a_bare_key_goes_to_the_daw_in_a_plugin_host_and_stays_in_a_standalone_one) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        for (const auto keyboard : {PluginViewHost::Options::Keyboard::shared_with_host,
                                    PluginViewHost::Options::Keyboard::owned}) {
            const bool standalone = keyboard == PluginViewHost::Options::Keyboard::owned;
            Fixture f;
            CHECK(f.open(keyboard));
            if (!f.editor_view)
                return;
            int hook_offers = 0;
            f.root.on_global_key = [&hook_offers](const KeyEvent&) {
                ++hook_offers;
                return false;
            };
            CHECK([f.editor_view acceptsFirstResponder] == (standalone ? YES : NO));
            if (standalone)
                CHECK([f.window makeFirstResponder:f.editor_view]);

            f.press(@" ", 49);
            const int after_bare = hook_offers;
            if (standalone) {
                CHECK(after_bare > 0);
                CHECK(f.daw.downs == 0);
                CHECK(f.window.firstResponder == f.editor_view);
            } else {
                CHECK(after_bare == 0);
                CHECK(f.daw.downs == 1);
                CHECK(f.window.firstResponder == f.daw);
            }

            // A Command chord reaches the hook in both; the plug-in host offers
            // it exactly once.
            f.press(@"k", 40, NSEventModifierFlagCommand);
            if (standalone)
                CHECK(hook_offers > after_bare);
            else
                CHECK(hook_offers == 1);
        }
    }
}
