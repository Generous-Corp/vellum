// The keyboard contract between a plug-in editor and its DAW, as Pulp's own
// plug-in host keeps it. A plug-in built on Vellum must behave the same way, or
// moving a product to Vellum silently breaks Logic's Musical Typing and
// transport keys for its users:
//
//  - a field that takes the keyboard gives it back to the DAW view that held it
//    before, never to the window (the end of the responder chain);
//  - the host taking the keyboard back ends the field's input instead of being
//    fought for it;
//  - a focus change with no input event (a script blurs a field) is noticed on
//    the next frame;
//  - focus is per editor, though the focus slot is process-wide;
//  - an open menu borrows only its navigation keys and returns the keyboard
//    when it closes;
//  - a DAW view that disappeared while the editor held the keyboard is replaced
//    by the DAW's content view, not by the window;
//  - a DAW that moves the keyboard to its own control while handling a key the
//    editor handed it keeps the keyboard.
//
// The window is created but never ordered in. Keys are delivered the way AppKit
// delivers them: -performKeyEquivalent: down the view hierarchy, then -keyDown:
// and -keyUp: to the window's first responder.

#include "framework_test.hpp"

#include <vellum/view/modal.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <objc/message.h>

#include <cstddef>
#include <functional>
#include <new>
#include <memory>
#include <vector>

// A DAW view: it can hold the keyboard and records the keys that reach it.
@interface ContractDawView : NSView
@property(nonatomic) int downs;
@property(nonatomic) int ups;
@property(nonatomic) int claimed;                 // transport keys taken as key equivalents
@property(nonatomic) BOOL claimsTransport;        // takes Space and Return before keyDown:
@property(nonatomic, strong) NSView* redirectTo;  // moves the keyboard here on a key
@end

@implementation ContractDawView
- (BOOL)acceptsFirstResponder { return YES; }
- (void)keyDown:(NSEvent*)event {
    ++_downs;
    if (_redirectTo) [self.window makeFirstResponder:_redirectTo];
}
- (void)keyUp:(NSEvent*)event { ++_ups; }
// A DAW offers key equivalents to its subviews (the plug-in editor among them)
// first, then may claim Space and Return for its transport.
- (BOOL)performKeyEquivalent:(NSEvent*)event {
    if ([super performKeyEquivalent:event]) return YES;
    if (_claimsTransport && (event.keyCode == 49 || event.keyCode == 36)) {
        ++_claimed;
        return YES;
    }
    return NO;
}
@end

// Counts the times the observed view is asked to redraw after `armed` is set.
@interface RedrawCounter : NSObject
@property(nonatomic) BOOL armed;
@property(nonatomic) int afterArmed;
@end

@implementation RedrawCounter
- (void)observeValueForKeyPath:(NSString*)keyPath
                      ofObject:(id)object
                        change:(NSDictionary*)change
                       context:(void*)context {
    if (_armed) ++_afterArmed;
}
@end

namespace {

using namespace vellum::view;

// A text field that runs a callback when it loses focus.
struct BlurCallbackField final : vellum::view::TextEditor {
    std::function<void()> on_blur;
    void on_focus_changed(bool gained) override {
        TextEditor::on_focus_changed(gained);
        if (!gained && on_blur) on_blur();
    }
};

// A text field that counts how often it lost focus.
struct CountingField final : TextEditor {
    int lost = 0;
    void on_focus_changed(bool gained) override {
        TextEditor::on_focus_changed(gained);
        if (!gained) ++lost;
    }
};

// A dialog button: Space and Enter press it; it declines every other key.
struct PressButton final : View {
    int presses = 0;
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down && (event.key == KeyCode::space || event.key == KeyCode::enter)) {
            ++presses;
            return true;
        }
        return false;
    }
};

// A text field inside a modal records keys that must reach the dialog before
// the DAW gets a chance to claim them as key equivalents.
struct ModalTextField final : TextEditor {
    int modal_keys = 0;
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down && (event.key == KeyCode::space || event.key == KeyCode::enter))
            ++modal_keys;
        return TextEditor::on_key_event(event);
    }
};

// A control that declines every key, counting what it was offered.
struct DecliningControl final : View {
    int offered = 0;
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down) ++offered;
        return false;
    }
};

// A control behind a dialog that would act on any key it was offered.
struct EagerControl final : View {
    int taken = 0;
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down) ++taken;
        return true;
    }
};

// Views a handler took out of the tree; kept alive until the process ends.
std::vector<std::unique_ptr<View>>& removed_views() {
    static std::vector<std::unique_ptr<View>> views;
    return views;
}

// A dialog control whose Tab handler removes it from the dialog and declines.
struct SelfRemovingControl final : View {
    bool left = false;
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down && event.key == KeyCode::tab && parent() != nullptr) {
            left = true;
            removed_views().push_back(parent()->remove_child(this));
        }
        return false;
    }
};

// A control whose Tab handler destroys it and puts a different control at the
// same address, focused. The slot is fixed, so the replacement lands there
// every time rather than when the allocator happens to reuse the block.
struct SameAddressControl final : View {
    alignas(std::max_align_t) static inline unsigned char slot[65536];
    static inline SameAddressControl* replacement = nullptr;
    static void* operator new(std::size_t size) {
        if (size > sizeof slot) throw std::bad_alloc();
        return slot;
    }
    static void operator delete(void*) {}

    bool replaces_itself = false;
    bool on_key_event(const KeyEvent& event) override {
        if (!replaces_itself || !event.is_down || event.key != KeyCode::tab) return false;
        View* dialog = parent();
        View* top = this;
        while (top->parent() != nullptr) top = top->parent();
        std::unique_ptr<View> self = dialog->remove_child(this);
        self.reset();  // `this` is gone: nothing below touches a member
        auto fresh = std::make_unique<SameAddressControl>();
        replacement = fresh.get();
        fresh->set_focusable(true);
        fresh->set_bounds({40, 120, 90, 30});
        dialog->add_child(std::move(fresh));
        transfer_input_focus(*top, replacement);
        return false;
    }
};

// A dialog control that runs a callback when it is offered Tab, then declines.
struct TabCallbackControl final : View {
    std::function<void()> on_tab;
    bool on_key_event(const KeyEvent& event) override {
        if (event.is_down && event.key == KeyCode::tab && on_tab) on_tab();
        return false;
    }
};

struct Editor {
    View root;
    CountingField* field = nullptr;
    std::unique_ptr<PluginViewHost> host;
    NSView* view = nil;

    bool open(NSView* parent) {
        auto f = std::make_unique<CountingField>();
        field = f.get();
        field->set_bounds({10, 10, 150, 40});
        root.add_child(std::move(f));
        root.set_bounds({0, 0, 400, 300});
        PluginViewHost::Options options;
        options.size = {400, 300};
        options.keyboard = PluginViewHost::Options::Keyboard::shared_with_host;
        host = PluginViewHost::create(root, options);
        if (!host)
            return false;
        host->attach_to_parent((__bridge void*)parent);
        view = (__bridge NSView*)host->native_handle();
        return view != nil;
    }

    void sync() {
        reinterpret_cast<void (*)(id, SEL)>(objc_msgSend)(view, sel_registerName("syncKeyFocus"));
    }
};

struct Daw {
    NSWindow* window = nil;
    ContractDawView* content = nil;  // the DAW's container view
    ContractDawView* keys = nil;     // the DAW view that holds its keyboard

    Daw() {
        window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 800, 300)
                                             styleMask:NSWindowStyleMaskBorderless
                                               backing:NSBackingStoreBuffered
                                                 defer:YES];
        content = [[ContractDawView alloc] initWithFrame:NSMakeRect(0, 0, 800, 300)];
        window.contentView = content;
        keys = [[ContractDawView alloc] initWithFrame:NSMakeRect(0, 0, 10, 10)];
        [content addSubview:keys];
        [window makeFirstResponder:keys];
    }

    NSEvent* key(NSEventType type, NSString* chars, unsigned short code,
                 NSEventModifierFlags flags = 0) {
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

    void press(NSString* chars, unsigned short code) {
        NSEvent* down = key(NSEventTypeKeyDown, chars, code);
        if (![window performKeyEquivalent:down])
            [window.firstResponder keyDown:down];
        [window.firstResponder keyUp:key(NSEventTypeKeyUp, chars, code)];
    }

    int daw_downs() const { return content.downs + keys.downs; }
};

NSString* function_key(unichar ch) {
    return [NSString stringWithCharacters:&ch length:1];
}

FRAMEWORK_TEST(a_field_returns_the_keyboard_to_the_daw_view_that_held_it) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        CHECK(daw.window.firstResponder == daw.keys);

        transfer_input_focus(e.root, e.field);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        transfer_input_focus(e.root, nullptr);
        e.sync();
        CHECK(daw.window.firstResponder == daw.keys);
        daw.press(@"a", 0);
        CHECK(daw.keys.downs == 1);
    }
}

FRAMEWORK_TEST(the_host_taking_the_keyboard_ends_the_fields_input) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        transfer_input_focus(e.root, e.field);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);
        CHECK(e.field->lost == 0);

        // The user clicks one of the DAW's own controls.
        CHECK([daw.window makeFirstResponder:daw.keys]);
        CHECK(focused_input_under_root(e.root) == nullptr);
        CHECK(e.field->lost == 1);
        CHECK(![e.view acceptsFirstResponder]);

        // The editor does not take the keyboard back on its own.
        e.sync();
        CHECK(daw.window.firstResponder == daw.keys);
    }
}

// A script blurs the field with no key or mouse event behind it. The next frame
// must notice and give the keyboard back; until then the editor would swallow
// every Musical Typing key.
FRAMEWORK_TEST(a_frame_returns_the_keyboard_after_a_blur_with_no_event) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        transfer_input_focus(e.root, e.field);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        e.field->release_input_focus();
        CHECK(focused_input_under_root(e.root) == nullptr);
        CHECK(daw.window.firstResponder == e.view);  // nothing has noticed yet

        e.host->present_first_frame();
        CHECK(daw.window.firstResponder == daw.keys);
    }
}

// The focus slot is process-wide. One editor's focused field must neither make
// a second editor take the keyboard nor be ended by it.
FRAMEWORK_TEST(focus_is_scoped_to_each_editor) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        NSView* left = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 400, 300)];
        NSView* right = [[NSView alloc] initWithFrame:NSMakeRect(400, 0, 400, 300)];
        [daw.content addSubview:left];
        [daw.content addSubview:right];
        Editor a;
        Editor b;
        CHECK(a.open(left));
        CHECK(b.open(right));
        if (!a.view || !b.view)
            return;

        transfer_input_focus(a.root, a.field);
        CHECK([a.view acceptsFirstResponder]);
        CHECK(![b.view acceptsFirstResponder]);
        b.sync();
        CHECK(daw.window.firstResponder != b.view);
        a.sync();
        CHECK(daw.window.firstResponder == a.view);

        [b.view resignFirstResponder];
        CHECK(focused_input_under_root(a.root) == a.field);
        CHECK(a.field->lost == 0);
    }
}

// An open menu borrows the keyboard for its navigation keys only. Musical
// Typing keys still reach the DAW, and closing the menu gives the keyboard back
// to the DAW view that held it.
FRAMEWORK_TEST(an_open_menu_borrows_only_its_navigation_keys) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        auto owned = std::make_unique<ComboBox>();
        ComboBox* combo = owned.get();
        combo->set_bounds({200, 10, 160, 24});
        combo->set_items({"A", "B", "C"});
        combo->set_focusable(true);
        e.root.add_child(std::move(owned));

        transfer_input_focus(e.root, combo);
        KeyEvent open;
        open.key = KeyCode::enter;
        open.is_down = true;
        CHECK(combo->on_key_event(open));
        CHECK(combo->is_open());
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.press(@"a", 0);
        daw.press(@"w", 13);
        CHECK(daw.daw_downs() == 2);
        CHECK(combo->is_open());

        daw.press(function_key(NSEndFunctionKey), 119);
        daw.press(@"\r", 36);
        CHECK(combo->selected() == 2);
        CHECK(!combo->is_open());
        CHECK(daw.daw_downs() == 2);
        e.sync();
        CHECK(daw.window.firstResponder == daw.keys);
    }
}

// The DAW tore down the view that held its keyboard while the editor had it.
// The keyboard goes back into the DAW's own chain (its content view), never to
// the window, where no DAW handler would see a key.
FRAMEWORK_TEST(a_vanished_daw_view_falls_back_to_the_daws_content_view) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        transfer_input_focus(e.root, e.field);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        [daw.keys removeFromSuperview];
        transfer_input_focus(e.root, nullptr);
        e.sync();
        CHECK(daw.window.firstResponder == daw.content);
        CHECK(daw.window.firstResponder != daw.window);
        daw.press(@"s", 1);
        CHECK(daw.content.downs == 1);
    }
}

// The DAW moves the keyboard to one of its own controls while handling a key the
// editor handed it. That is the DAW taking the keyboard, as a click on its
// control is: the editor must not take it back after the forward, and the
// field's input ends.
FRAMEWORK_TEST(a_daw_that_takes_the_keyboard_during_a_forwarded_key_keeps_it) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        transfer_input_focus(e.root, e.field);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        // A DAW that only handles the chord leaves the field typing.
        [e.view keyDown:daw.key(NSEventTypeKeyDown, @"s", 1, NSEventModifierFlagCommand)];
        CHECK(daw.content.downs == 1);
        CHECK(focused_input_under_root(e.root) == e.field);
        CHECK(daw.window.firstResponder == e.view);

        // A DAW that focuses its own control while handling the chord keeps it.
        daw.content.redirectTo = daw.keys;
        [e.view keyDown:daw.key(NSEventTypeKeyDown, @"f", 3, NSEventModifierFlagCommand)];
        CHECK(daw.content.downs == 2);
        CHECK(daw.window.firstResponder == daw.keys);
        CHECK(focused_input_under_root(e.root) == nullptr);
        CHECK(e.field->lost == 1);
        e.sync();
        e.host->present_first_frame();
        CHECK(daw.window.firstResponder == daw.keys);
    }
}

// A scripted dialog is a claimed popover whose accessible role is dialog. It
// keeps the keys that operate it, as a ModalOverlay does: Tab and Shift-Tab move
// focus and wrap inside it. A claimed popover with no dialog role is a menu for
// keyboard purposes, so Tab goes to the DAW. Musical Typing keys reach the DAW
// in both.
FRAMEWORK_TEST(a_dialog_role_popover_keeps_tab_and_a_plain_popover_does_not) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        for (const bool dialog : {true, false}) {
            Daw daw;
            Editor e;
            CHECK(e.open(daw.content));
            if (!e.view)
                return;
            auto popover_owned = std::make_unique<View>();
            View* popover = popover_owned.get();
            popover->set_bounds({50, 50, 300, 200});
            auto first_owned = std::make_unique<View>();
            View* first = first_owned.get();
            first->set_focusable(true);
            first->set_bounds({10, 10, 80, 30});
            popover->add_child(std::move(first_owned));
            auto second_owned = std::make_unique<View>();
            View* second = second_owned.get();
            second->set_focusable(true);
            second->set_bounds({110, 10, 80, 30});
            popover->add_child(std::move(second_owned));
            e.root.add_child(std::move(popover_owned));
            if (dialog)
                popover->set_access_role(View::AccessRole::dialog);
            popover->claim_overlay();
            popover->set_overlay_consumes_outside_click(true);
            transfer_input_focus(e.root, first);
            e.sync();
            CHECK(daw.window.firstResponder == e.view);

            daw.press(@"a", 0);
            CHECK(daw.daw_downs() == 1);
            daw.press(@"\t", 48);
            if (dialog) {
                CHECK(focused_input_under_root(e.root) == second);
                daw.press(@"\t", 48);
                CHECK(focused_input_under_root(e.root) == first);
                CHECK(daw.daw_downs() == 1);
            } else {
                CHECK(daw.daw_downs() == 2);
            }
        }
    }
}

// Open a ModalOverlay over the editor with the given controls, left to right.
ModalOverlay* open_dialog(Editor& e, std::vector<std::unique_ptr<View>> controls) {
    auto modal = std::make_unique<ModalOverlay>();
    ModalOverlay* dialog = modal.get();
    modal->set_bounds({0, 0, 400, 300});
    float x = 40;
    for (auto& control : controls) {
        control->set_focusable(true);
        control->set_bounds({x, 120, 90, 30});
        x += 110;
        modal->add_child(std::move(control));
    }
    e.root.add_child(std::move(modal));
    return dialog;
}

// A control focused behind an open dialog is inert: Tab moves the focus into the
// dialog instead of reaching that control, and the dialog's other keys do not
// reach it either. Musical Typing keys still reach the DAW.
FRAMEWORK_TEST(a_dialog_takes_tab_from_a_control_focused_behind_it) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        auto behind_owned = std::make_unique<EagerControl>();
        EagerControl* behind = behind_owned.get();
        behind->set_focusable(true);
        behind->set_bounds({10, 250, 40, 30});
        e.root.add_child(std::move(behind_owned));
        transfer_input_focus(e.root, behind);

        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<PressButton>());
        View* first = controls.back().get();
        controls.push_back(std::make_unique<PressButton>());
        open_dialog(e, std::move(controls));
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.press(@" ", 49);
        daw.press(@"\r", 36);
        CHECK(behind->taken == 0);
        daw.press(@"\t", 48);
        CHECK(focused_input_under_root(e.root) == first);
        CHECK(behind->taken == 0);
        daw.press(@"a", 0);
        CHECK(daw.daw_downs() == 1);
    }
}

// The dialog keeps Space, Return and the arrows even when its focused control
// declines them, and even from a DAW that claims Space and Return as key
// equivalents before keyDown:. A control that acts on Space acts exactly once.
FRAMEWORK_TEST(a_dialog_keeps_its_keys_from_a_daw_that_claims_transport) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        daw.content.claimsTransport = YES;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<DecliningControl>());
        auto* declining = static_cast<DecliningControl*>(controls.back().get());
        controls.push_back(std::make_unique<PressButton>());
        auto* button = static_cast<PressButton*>(controls.back().get());
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, declining);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.press(@" ", 49);
        daw.press(@"\r", 36);
        daw.press(function_key(NSDownArrowFunctionKey), 125);
        daw.press(function_key(NSLeftArrowFunctionKey), 123);
        CHECK(declining->offered == 4);
        CHECK(daw.daw_downs() == 0);
        CHECK(daw.content.claimed == 0);

        transfer_input_focus(e.root, button);
        daw.press(@" ", 49);
        CHECK(button->presses == 1);
        CHECK(daw.content.claimed == 0);
        CHECK(daw.daw_downs() == 0);

        // Musical Typing still reaches the DAW.
        daw.press(@"w", 13);
        CHECK(daw.daw_downs() == 1);
    }
}

// A text field inside a dialog owns plain text, but the dialog still owns its
// Space and Return key equivalents before the DAW can claim transport.
FRAMEWORK_TEST(a_modal_text_field_receives_key_equivalents_before_the_daw) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        daw.content.claimsTransport = YES;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<ModalTextField>());
        auto* field = static_cast<ModalTextField*>(controls.back().get());
        controls.push_back(std::make_unique<PressButton>());
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, field);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.press(@" ", 49);
        daw.press(@"\r", 36);
        CHECK(field->modal_keys == 2);
        CHECK(daw.content.claimed == 0);
        CHECK(daw.daw_downs() == 0);
    }
}

// Tab from a text field inside a dialog moves to the dialog's next control, and
// Tab from there wraps back to the field.
FRAMEWORK_TEST(tab_moves_between_a_dialogs_text_field_and_its_controls) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<TextEditor>());
        View* field = controls.back().get();
        controls.push_back(std::make_unique<PressButton>());
        View* button = controls.back().get();
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, field);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.press(@"\t", 48);
        CHECK(focused_input_under_root(e.root) == button);
        daw.press(@"\t", 48);
        CHECK(focused_input_under_root(e.root) == field);
        CHECK(daw.daw_downs() == 0);
    }
}

FRAMEWORK_TEST(tab_skips_a_hidden_dialog_button_before_space_activates_the_next_one) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        daw.content.claimsTransport = YES;
        Editor editor;
        CHECK(editor.open(daw.content));
        if (!editor.view)
            return;

        auto first = std::make_unique<PressButton>();
        auto middle = std::make_unique<PressButton>();
        auto last = std::make_unique<PressButton>();
        auto* first_button = first.get();
        auto* middle_button = middle.get();
        auto* last_button = last.get();
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::move(first));
        controls.push_back(std::move(middle));
        controls.push_back(std::move(last));
        open_dialog(editor, std::move(controls));
        transfer_input_focus(editor.root, first_button);
        editor.sync();
        CHECK(daw.window.firstResponder == editor.view);

        daw.press(@"\t", 48);
        CHECK(focused_input_under_root(editor.root) == middle_button);
        daw.press(@" ", 49);
        CHECK(middle_button->presses == 1);
        CHECK(last_button->presses == 0);

        transfer_input_focus(editor.root, first_button);
        middle_button->set_visible(false);
        daw.press(@"\t", 48);
        CHECK(focused_input_under_root(editor.root) == last_button);
        daw.press(@" ", 49);
        CHECK(middle_button->presses == 1);
        CHECK(last_button->presses == 1);
        CHECK(daw.content.claimed == 0);
        CHECK(daw.daw_downs() == 0);
    }
}

// A control that removes itself while handling Tab must not be touched again;
// focus moves to a control still in the dialog.
FRAMEWORK_TEST(a_dialog_control_removed_by_its_tab_handler_is_not_touched) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<SelfRemovingControl>());
        auto* leaving = static_cast<SelfRemovingControl*>(controls.back().get());
        controls.push_back(std::make_unique<PressButton>());
        View* staying = controls.back().get();
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, leaving);
        e.sync();

        daw.press(@"\t", 48);
        CHECK(leaving->left);
        CHECK(focused_input_under_root(e.root) == staying);
        CHECK(daw.daw_downs() == 0);
    }
}

// A text field, or an open menu, left focused behind a dialog is as inert as
// the rest of the content behind it: the dialog's keys never reach it, Tab
// moves the focus into the dialog, and Musical Typing keys reach the DAW
// instead of typing into the field.
FRAMEWORK_TEST(a_field_or_menu_focused_behind_a_dialog_is_inert) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        for (const bool menu : {false, true}) {
            Daw daw;
            Editor e;
            CHECK(e.open(daw.content));
            if (!e.view)
                return;
            ComboBox* combo = nullptr;
            View* behind = e.field;
            if (menu) {
                auto owned = std::make_unique<ComboBox>();
                combo = owned.get();
                combo->set_bounds({200, 10, 160, 24});
                combo->set_items({"A", "B", "C"});
                combo->set_focusable(true);
                e.root.add_child(std::move(owned));
                behind = combo;
            }
            transfer_input_focus(e.root, behind);
            if (combo != nullptr) {
                KeyEvent open;
                open.key = KeyCode::enter;
                open.is_down = true;
                CHECK(combo->on_key_event(open));
            }
            const int selected_before = combo != nullptr ? combo->selected() : 0;
            std::vector<std::unique_ptr<View>> controls;
            controls.push_back(std::make_unique<PressButton>());
            View* first = controls.back().get();
            controls.push_back(std::make_unique<PressButton>());
            open_dialog(e, std::move(controls));
            e.sync();
            CHECK(daw.window.firstResponder == e.view);

            daw.press(@" ", 49);
            daw.press(@"\r", 36);
            daw.press(function_key(NSDownArrowFunctionKey), 125);
            CHECK(daw.daw_downs() == 0);
            CHECK(e.field->text().empty());
            if (combo != nullptr) {
                CHECK(combo->selected() == selected_before);
            }

            daw.press(@"a", 0);
            CHECK(daw.daw_downs() == 1);
            CHECK(e.field->text().empty());

            daw.press(@"\t", 48);
            CHECK(focused_input_under_root(e.root) == first);
            CHECK(daw.daw_downs() == 1);
        }
    }
}

// A Tab handler that replaces its control with another at the same address, and
// focuses it, has moved the focus: the host must compare identity, not address,
// and leave the replacement focused instead of tabbing on from it.
FRAMEWORK_TEST(a_dialog_control_replaced_at_its_address_keeps_the_handlers_focus) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        auto original = std::make_unique<SameAddressControl>();
        auto* original_ptr = original.get();
        original->replaces_itself = true;
        controls.push_back(std::move(original));
        controls.push_back(std::make_unique<PressButton>());
        controls.push_back(std::make_unique<PressButton>());
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, original_ptr);
        e.sync();

        daw.press(@"\t", 48);
        CHECK(SameAddressControl::replacement == original_ptr);  // same address
        CHECK(focused_input_under_root(e.root) == SameAddressControl::replacement);
        CHECK(daw.daw_downs() == 0);
    }
}

// A DAW that moves the keyboard to one of its own controls while handling a key
// the editor forwarded keeps it, even while a dialog is open.
FRAMEWORK_TEST(a_daw_control_keeps_the_keyboard_it_took_from_a_dialog) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        ContractDawView* control = [[ContractDawView alloc] initWithFrame:NSMakeRect(20, 0, 10, 10)];
        [daw.content addSubview:control];
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<PressButton>());
        View* button = controls.back().get();
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, button);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.keys.redirectTo = control;
        daw.content.redirectTo = control;
        NSEvent* down = daw.key(NSEventTypeKeyDown, @"a", 0);
        [daw.window.firstResponder keyDown:down];
        CHECK(daw.daw_downs() == 1);
        CHECK(daw.window.firstResponder == control);
        e.host->present_first_frame();
        CHECK(daw.window.firstResponder == control);
    }
}

// A key forwarded to the DAW gets its release, even when the user focuses a
// text field between the press and the release.
FRAMEWORK_TEST(a_forwarded_press_gets_its_release_after_a_focus_change) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<PressButton>());
        View* button = controls.back().get();
        controls.push_back(std::make_unique<TextEditor>());
        View* field = controls.back().get();
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, button);
        e.sync();

        [daw.window.firstResponder keyDown:daw.key(NSEventTypeKeyDown, @"a", 0)];
        CHECK(daw.daw_downs() == 1);
        transfer_input_focus(e.root, field);
        e.sync();
        [daw.window.firstResponder keyUp:daw.key(NSEventTypeKeyUp, @"a", 0)];
        CHECK(daw.content.ups + daw.keys.ups == 1);
    }
}

// An autorepeat of a forwarded press, after a text field took focus, still goes
// to the DAW, and so does the release.
FRAMEWORK_TEST(a_forwarded_press_keeps_its_ownership_through_repeats) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<PressButton>());
        View* button = controls.back().get();
        controls.push_back(std::make_unique<TextEditor>());
        View* field = controls.back().get();
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, button);
        e.sync();

        [daw.window.firstResponder keyDown:daw.key(NSEventTypeKeyDown, @"a", 0)];
        transfer_input_focus(e.root, field);
        e.sync();
        NSEvent* repeat = [NSEvent keyEventWithType:NSEventTypeKeyDown
                                           location:NSZeroPoint
                                      modifierFlags:0
                                          timestamp:2.0
                                       windowNumber:daw.window.windowNumber
                                            context:nil
                                         characters:@"a"
                        charactersIgnoringModifiers:@"a"
                                          isARepeat:YES
                                            keyCode:0];
        [daw.window.firstResponder keyDown:repeat];
        CHECK(daw.daw_downs() == 2);
        CHECK(static_cast<TextEditor*>(field)->text().empty());
        [daw.window.firstResponder keyUp:daw.key(NSEventTypeKeyUp, @"a", 0)];
        CHECK(daw.content.ups + daw.keys.ups == 1);
    }
}

// A Tab handler that tears the editor down (a script closing the plug-in
// window) must leave the host touching neither the destroyed root nor the
// destroyed native view when the handler returns.
FRAMEWORK_TEST(a_dialog_tab_handler_may_destroy_the_editor) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<TabCallbackControl>());
        auto* closer = static_cast<TabCallbackControl*>(controls.back().get());
        controls.push_back(std::make_unique<PressButton>());
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, closer);
        e.sync();
        closer->on_tab = [&e] { e.host.reset(); };

        NSEvent* tab = daw.key(NSEventTypeKeyDown, @"\t", 48);
        [daw.window.firstResponder keyDown:tab];
        CHECK(e.host == nullptr);
        CHECK(daw.daw_downs() == 0);
    }
}

// The DAW takes the keyboard (moves first responder to its own control) and the
// field's focus-loss callback closes the editor. Once the editor is closed the
// host must not message its view again.
FRAMEWORK_TEST(a_host_grab_whose_blur_closes_the_editor_leaves_its_view_alone) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        for (const bool forwarded : {true, false}) {
            Daw daw;
            Editor e;
            CHECK(e.open(daw.content));
            if (!e.view)
                return;
            auto field_owned = std::make_unique<BlurCallbackField>();
            BlurCallbackField* field = field_owned.get();
            field->set_bounds({10, 60, 150, 40});
            e.root.add_child(std::move(field_owned));
            transfer_input_focus(e.root, field);
            e.sync();
            CHECK(daw.window.firstResponder == e.view);

            NSView* view = e.view;
            RedrawCounter* counter = [RedrawCounter new];
            [view addObserver:counter forKeyPath:@"needsDisplay" options:0 context:nullptr];
            field->on_blur = [&e, counter] {
                e.host.reset();
                counter.armed = YES;
            };
            if (forwarded) {
                // A chord the field declines goes to the DAW, which moves the
                // keyboard to its own control while handling it.
                daw.content.redirectTo = daw.keys;
                [daw.window.firstResponder
                    keyDown:daw.key(NSEventTypeKeyDown, @"s", 1, NSEventModifierFlagCommand)];
            } else {
                // The user clicks one of the DAW's own controls.
                [daw.window makeFirstResponder:daw.keys];
            }
            CHECK(e.host == nullptr);
            CHECK(daw.window.firstResponder == daw.keys);
            CHECK(counter.afterArmed == 0);
            [view removeObserver:counter forKeyPath:@"needsDisplay"];
        }
    }
}

// The DAW takes the keyboard while handling a forwarded Space and gets its
// release directly. Later a dialog opens: Space presses its button rather than
// going to the DAW as if it were still the old press.
FRAMEWORK_TEST(a_dialog_after_a_host_grab_keeps_its_keys) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        Daw daw;
        Editor e;
        CHECK(e.open(daw.content));
        if (!e.view)
            return;
        auto popover_owned = std::make_unique<View>();
        View* popover = popover_owned.get();
        popover->set_bounds({50, 50, 200, 100});
        e.root.add_child(std::move(popover_owned));
        popover->claim_overlay();
        popover->set_overlay_consumes_outside_click(true);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.content.redirectTo = daw.keys;
        [daw.window.firstResponder keyDown:daw.key(NSEventTypeKeyDown, @" ", 49)];
        CHECK(daw.daw_downs() == 1);
        CHECK(daw.window.firstResponder == daw.keys);
        [daw.window.firstResponder keyUp:daw.key(NSEventTypeKeyUp, @" ", 49)];
        daw.content.redirectTo = nil;

        removed_views().push_back(e.root.remove_child(popover));
        std::vector<std::unique_ptr<View>> controls;
        controls.push_back(std::make_unique<PressButton>());
        auto* button = static_cast<PressButton*>(controls.back().get());
        open_dialog(e, std::move(controls));
        transfer_input_focus(e.root, button);
        e.sync();
        CHECK(daw.window.firstResponder == e.view);

        daw.press(@" ", 49);
        CHECK(button->presses == 1);
        CHECK(daw.daw_downs() == 1);
    }
}

} // namespace

int main() {
    return framework_test::run_all();
}
