// Which keys an embedded editor keeps while it holds the keyboard, and where a
// kept key goes. Platform editor windows share these rules.

#include "framework_test.hpp"

#include <vellum/view/modal.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/view.hpp>

#include <functional>
#include <memory>
#include <vector>

using namespace vellum::view;

namespace {

using Answer = PluginKeyDisposition;

struct Control : View {
    bool navigation = false;
    bool takes = false;
    std::vector<KeyEvent> keys;
    std::function<void()> on_key;
    bool accepts_navigation_input() const override { return navigation; }
    bool on_key_event(const KeyEvent& event) override {
        keys.push_back(event);
        if (on_key) on_key();
        return takes;
    }
};

template <typename T>
T* add(View& parent) {
    auto child = std::make_unique<T>();
    T* raw = child.get();
    raw->set_bounds({0, 0, 50, 20});
    raw->set_focusable(true);
    parent.add_child(std::move(child));
    return raw;
}

struct Tree {
    View root;
    bool open = true;
    int hook = 0;
    bool hook_takes = false;
    Tree() {
        root.set_bounds({0, 0, 400, 300});
        root.on_global_key = [this](const KeyEvent&) { ++hook; return hook_takes; };
    }
    void focus(View* view) { transfer_input_focus(root, view); }
    View* focused() { return focused_input_under_root(root); }
    Answer press(KeyCode key, std::uint16_t modifiers = 0, bool shares = true) {
        PluginKeyOffer offer;
        offer.key = {key, modifiers, true, false};
        return route_editor_key(root, offer, [this] { return open; }, shares);
    }
};

constexpr KeyCode kLetter = static_cast<KeyCode>('a');

FRAMEWORK_TEST(only_a_field_a_navigation_view_or_an_overlay_needs_the_keyboard) {
    Tree t;
    auto* knob = add<Control>(t.root);
    auto* grid = add<Control>(t.root);
    grid->navigation = true;
    auto* field = add<TextEditor>(t.root);
    CHECK(!editor_needs_keyboard(t.root));
    t.focus(knob);
    CHECK(!editor_needs_keyboard(t.root));
    t.focus(grid);
    CHECK(editor_needs_keyboard(t.root));
    t.focus(field);
    CHECK(editor_needs_keyboard(t.root));
    t.focus(nullptr);
    CHECK(!editor_needs_keyboard(t.root));
    add<ModalOverlay>(t.root);
    CHECK(editor_needs_keyboard(t.root));
}

FRAMEWORK_TEST(a_text_field_keeps_typing_and_hands_on_chords_it_does_not_use) {
    Tree t;
    auto* field = add<TextEditor>(t.root);
    field->set_text("abc");
    t.focus(field);
    CHECK(t.press(kLetter) == Answer::insert_as_text);
    CHECK(t.press(KeyCode::space) == Answer::insert_as_text);
    CHECK(t.press(KeyCode::left) == Answer::consumed);
    // Select all, spelled for this platform.
#if defined(__APPLE__)
    CHECK(t.press(kLetter, kModCmd) == Answer::consumed);
#else
    CHECK(t.press(kLetter, kModCtrl) == Answer::consumed);
#endif
    t.hook = 0;
    CHECK(t.press(static_cast<KeyCode>('q'), kModCtrl) == Answer::forward_to_host);
    CHECK(t.hook == 1);
    t.hook_takes = true;
    CHECK(t.press(static_cast<KeyCode>('q'), kModCtrl) == Answer::consumed);
}

FRAMEWORK_TEST(a_menu_keeps_navigation_keys_and_hands_on_the_rest) {
    Tree t;
    auto* menu = add<Control>(t.root);
    menu->navigation = true;
    t.focus(menu);
    // Kept even when the menu does nothing with it.
    CHECK(t.press(KeyCode::down) == Answer::consumed);
    CHECK(menu->keys.size() == 1);
    CHECK(t.press(KeyCode::space) == Answer::forward_to_host);
    CHECK(t.press(kLetter) == Answer::forward_to_host);
    CHECK(t.press(KeyCode::tab) == Answer::forward_to_host);
    CHECK(menu->keys.size() == 1);
}

FRAMEWORK_TEST(tab_leaves_a_text_field_for_the_next_control) {
    Tree t;
    auto* first = add<Control>(t.root);
    auto* field = add<TextEditor>(t.root);
    auto* last = add<Control>(t.root);
    t.focus(field);
    CHECK(t.press(KeyCode::tab) == Answer::consumed);
    CHECK(t.focused() == last);
    t.focus(field);
    CHECK(t.press(KeyCode::tab, kModShift) == Answer::consumed);
    CHECK(t.focused() == first);
}

FRAMEWORK_TEST(a_dialog_keeps_its_keys_and_tab_stays_inside_it) {
    Tree t;
    auto* behind = add<TextEditor>(t.root);
    auto* dialog = add<ModalOverlay>(t.root);
    dialog->set_focusable(false);
    auto* ok = add<Control>(*dialog);
    auto* cancel = add<Control>(*dialog);
    int dismissed = 0;
    dialog->on_dismiss = [&] { ++dismissed; };

    // The field behind is inert, so its keys are not text.
    t.focus(behind);
    CHECK(!text_field_owns_keys(t.root));
    CHECK(t.press(KeyCode::space) == Answer::consumed);
    CHECK(t.press(kLetter) == Answer::forward_to_host);
    CHECK(t.press(KeyCode::tab) == Answer::consumed);
    CHECK(t.focused() == ok);
    CHECK(t.press(KeyCode::tab) == Answer::consumed);
    CHECK(t.focused() == cancel);
    CHECK(t.press(KeyCode::tab) == Answer::consumed);
    CHECK(t.focused() == ok);
    CHECK(t.press(KeyCode::space) == Answer::consumed);
    CHECK(ok->keys.back().key == KeyCode::space);
    CHECK(t.press(KeyCode::escape) == Answer::consumed);
    CHECK(dismissed == 1);
}

FRAMEWORK_TEST(nothing_is_touched_after_a_handler_closes_the_editor) {
    Tree t;
    auto* dialog = add<ModalOverlay>(t.root);
    dialog->set_focusable(false);
    auto* ok = add<Control>(*dialog);
    add<Control>(*dialog);
    ok->on_key = [&] { t.open = false; };
    t.focus(ok);
    CHECK(t.press(KeyCode::tab) == Answer::consumed);
    CHECK(t.focused() == ok);
    CHECK(t.hook == 0);
}

FRAMEWORK_TEST(a_release_reaches_the_hook_and_the_focused_view) {
    Tree t;
    auto* knob = add<Control>(t.root);
    t.focus(knob);
    PluginKeyOffer offer;
    offer.key = {kLetter, 0, false, false};
    CHECK(route_editor_key(t.root, offer, [] { return true; }) == Answer::consumed);
    CHECK(t.hook == 1);
    CHECK(knob->keys.size() == 1 && !knob->keys.back().is_down);
}

FRAMEWORK_TEST(an_editor_that_owns_the_keyboard_keeps_plain_keys) {
    Tree t;
    CHECK(t.press(KeyCode::space, 0, false) == Answer::consumed);
    CHECK(t.hook == 1);
    CHECK(t.press(static_cast<KeyCode>('q'), kModCtrl, false) == Answer::forward_to_host);
    CHECK(t.hook == 2);
}

FRAMEWORK_TEST(losing_the_keyboard_ends_the_field_but_not_a_knob) {
    Tree t;
    auto* knob = add<Control>(t.root);
    auto* field = add<TextEditor>(t.root);
    t.focus(knob);
    CHECK(!end_editor_key_input(t.root));
    CHECK(t.focused() == knob);
    t.focus(field);
    CHECK(end_editor_key_input(t.root));
    CHECK(t.focused() == nullptr);
}

}  // namespace

int main() { return framework_test::run_all(); }
