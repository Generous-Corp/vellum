// A plug-in editor shares the keyboard with its DAW. With nothing in the editor
// that needs keys, it must not be the window's first responder and every key
// must reach the host untouched (Musical Typing, transport). While a text field
// holds focus the editor takes the keyboard and keeps the typed keys.
//
// The window is created but never ordered in. Keys are delivered the way
// AppKit delivers them: -performKeyEquivalent: to the view hierarchy first,
// then -keyDown: / -keyUp: to the window's first responder.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/view/context_menu.hpp>
#include <vellum/view/modal.hpp>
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

// A view that claims the keyboard for navigation while focused and answers
// every key it is offered, as a step grid or piano roll with arrow-key
// navigation would.
struct NavigatingGrid final : View {
    int downs = 0;
    bool accepts_navigation_input() const override { return true; }
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down) ++downs;
        return true;
    }
};

struct Fixture {
    NSWindow* window = nil;
    KeyRecordingHost* daw = nil;
    NSView* editor_view = nil;
    View root;
    View* knob = nullptr;
    TextEditor* field = nullptr;
    NavigatingGrid* grid = nullptr;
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
        framework_test::place(*knob, {0, 0, 100, 100});
        root.add_child(std::move(k));
        auto f = std::make_unique<TextEditor>();
        field = f.get();
        framework_test::place(*field, {200, 0, 150, 40});
        root.add_child(std::move(f));
        auto g = std::make_unique<NavigatingGrid>();
        grid = g.get();
        grid->set_focusable(true);
        framework_test::place(*grid, {0, 150, 200, 100});
        root.add_child(std::move(g));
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

// A right-click that opens a menu brings the keyboard with it. The menu used to
// get it only with the next frame, so an Escape before that went to the DAW and
// left the menu open.
FRAMEWORK_TEST(a_menu_from_a_right_click_has_the_keyboard_at_once) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Fixture f;
        CHECK(f.open());
        if (!f.editor_view)
            return;
        const auto plain_children = f.root.child_count();
        f.knob->on_context_menu = [&](vellum::view::Point at) {
            ContextMenu::show(&f.root, at, {{1, "One"}}, [](std::optional<int>) {});
        };
        // One that opens nothing leaves the DAW's keyboard alone.
        [f.editor_view rightMouseDown:f.mouse(NSEventTypeRightMouseDown, 300, 200)];
        [f.editor_view rightMouseUp:f.mouse(NSEventTypeRightMouseUp, 300, 200)];
        CHECK(f.window.firstResponder == f.daw);

        [f.editor_view rightMouseDown:f.mouse(NSEventTypeRightMouseDown, 50, 50)];
        CHECK(f.root.child_count() == plain_children + 1);
        CHECK(f.window.firstResponder == f.editor_view);
        const int before = f.daw.downs;
        f.press(@"\x1b", 53);
        CHECK(f.root.child_count() == plain_children);
        CHECK(f.daw.downs == before);
        CHECK(f.window.firstResponder == f.daw);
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

// Logic's Musical Typing keys, its octave and velocity keys, and Space for
// transport, as AppKit key codes.
struct DawKey {
    NSString* chars;
    unsigned short code;
};
const DawKey kDawKeys[] = {{@"a", 0}, {@"w", 13}, {@"s", 1}, {@"z", 6}, {@"c", 8}, {@" ", 49}};

NSString* function_key(unichar ch) {
    return [NSString stringWithCharacters:&ch length:1];
}

// A view that holds the keyboard for navigation keeps the navigation keys and
// nothing else: every Musical Typing key still reaches the DAW, down and up,
// whether the last click landed on a plain control or on the navigation view.
FRAMEWORK_TEST(musical_typing_keys_reach_the_host_while_a_navigation_view_holds_the_keyboard) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Fixture f;
        CHECK(f.open());
        if (!f.editor_view)
            return;

        // After a click on a control that takes no keys.
        [f.editor_view mouseDown:f.mouse(NSEventTypeLeftMouseDown, 50, 50)];
        [f.editor_view mouseUp:f.mouse(NSEventTypeLeftMouseUp, 50, 50)];
        for (const auto& k : kDawKeys)
            f.press(k.chars, k.code);
        CHECK(f.daw.downs == 6);
        CHECK(f.daw.ups == 6);

        // After a click on the navigation view, which takes the keyboard.
        [f.editor_view mouseDown:f.mouse(NSEventTypeLeftMouseDown, 50, 200)];
        [f.editor_view mouseUp:f.mouse(NSEventTypeLeftMouseUp, 50, 200)];
        CHECK(focused_input_under_root(f.root) == f.grid);
        CHECK(f.window.firstResponder == f.editor_view);
        for (const auto& k : kDawKeys)
            f.press(k.chars, k.code);
        CHECK(f.daw.downs == 12);
        CHECK(f.daw.ups == 12);
        CHECK(f.grid->downs == 0);

        // The navigation keys stay with the view.
        f.press(function_key(NSRightArrowFunctionKey), 124);
        f.press(function_key(NSDownArrowFunctionKey), 125);
        CHECK(f.grid->downs == 2);
        CHECK(f.daw.downs == 12);

        // Handing keys to the DAW costs the view neither its focus nor the
        // editor its hold on the keyboard.
        CHECK(focused_input_under_root(f.root) == f.grid);
        CHECK(f.window.firstResponder == f.editor_view);
    }
}

// A button in a dialog: Space and Enter press it, and it takes no other key.
struct DialogButton final : View {
    int presses = 0;
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down && (event.key == KeyCode::space || event.key == KeyCode::enter)) {
            ++presses;
            return true;
        }
        return false;
    }
};

// A modal dialog is something the user works in, so it keeps the keys that
// operate it: Tab and Shift-Tab move between its controls, Space presses one,
// Escape dismisses it. Every other key, Musical Typing included, still reaches
// the DAW.
FRAMEWORK_TEST(a_modal_keeps_its_keys_and_hands_the_daw_every_other_key) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Fixture f;
        CHECK(f.open());
        if (!f.editor_view)
            return;
        bool dismissed = false;
        auto modal = std::make_unique<ModalOverlay>();
        framework_test::place(*modal, {0, 0, 400, 300});
        modal->on_dismiss = [&dismissed] { dismissed = true; };
        auto first_owned = std::make_unique<DialogButton>();
        DialogButton* first = first_owned.get();
        first->set_focusable(true);
        first->set_bounds({100, 120, 90, 40});
        modal->add_child(std::move(first_owned));
        auto second_owned = std::make_unique<DialogButton>();
        DialogButton* second = second_owned.get();
        second->set_focusable(true);
        second->set_bounds({210, 120, 90, 40});
        modal->add_child(std::move(second_owned));
        f.root.add_child(std::move(modal));
        f.sync();
        CHECK(f.window.firstResponder == f.editor_view);

        // Musical Typing keys reach the DAW with nothing focused in the dialog.
        f.press(@"a", 0);
        f.press(@"w", 13);
        CHECK(f.daw.downs == 2);
        CHECK(f.daw.ups == 2);

        // Tab and Shift-Tab move focus between the dialog's controls and wrap
        // inside it: focus never lands on the knob or field behind the dialog.
        transfer_input_focus(f.root, first);
        f.sync();
        f.press(@"\t", 48);
        CHECK(focused_input_under_root(f.root) == second);
        f.press(@"\t", 48);
        CHECK(focused_input_under_root(f.root) == first);
        f.press(@"\x19", 48, NSEventModifierFlagShift);
        CHECK(focused_input_under_root(f.root) == second);
        f.press(@"\x19", 48, NSEventModifierFlagShift);
        CHECK(focused_input_under_root(f.root) == first);
        CHECK(f.daw.downs == 2);

        // Space presses the focused control.
        f.press(@" ", 49);
        CHECK(first->presses == 1);
        CHECK(f.daw.downs == 2);

        // With a control focused, other keys still go to the DAW.
        f.press(@"s", 1);
        CHECK(f.daw.downs == 3);
        CHECK(f.daw.ups == 3);
        CHECK(focused_input_under_root(f.root) == first);
        CHECK(f.window.firstResponder == f.editor_view);

        f.press(@"\x1b", 53);
        CHECK(dismissed);
        CHECK(f.daw.downs == 3);
    }
}

} // namespace

int main(int argc, char** argv) {
    return framework_test::run_all(argc, argv);
}

// A plug-in may close its editor from inside a key handler. The host's view is
// still on AppKit's stack then, so the input method keeps it alive until it
// returns: under NSZombieEnabled (set on this test) a message to a freed view
// aborts.
FRAMEWORK_TEST(a_key_handler_that_closes_the_editor_does_not_free_the_view_mid_dispatch) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Fixture f;
        // Open and settle inside a pool of their own, so nothing the open
        // autoreleased (the first paint keeps the view alive that way) still
        // holds the view: the DAW's view and the host are its only owners.
        @autoreleasepool {
            CHECK(f.open());
        }
        if (!f.editor_view)
            return;
        bool closed = false;
        // The handler closes the editor inside its own autorelease pool, as a
        // plug-in's close path may. AppKit's removeFromSuperview autoreleases
        // the view, so without that pool the view would outlive the handler by
        // AppKit's doing; with it, only the input method's keep-alive does.
        f.root.on_global_key = [&f, &closed](const KeyEvent&) {
            @autoreleasepool {
                f.host->detach();
                f.host.reset();
            }
            closed = true;
            return true;
        };
        NSView* view = f.editor_view;
        f.editor_view = nil;
        NSEvent* chord = f.key(NSEventTypeKeyDown, @"w", 13, NSEventModifierFlagCommand);
        BOOL handled = NO;
        @autoreleasepool {
            handled = [view performKeyEquivalent:chord];
        }
        // The view may be gone now; it is not messaged again.
        CHECK(closed);  // control: the handler ran and closed the editor
        CHECK(handled == YES);
    }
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
