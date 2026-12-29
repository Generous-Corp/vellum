// The Windows editor window's keyboard, driven with real key messages to
// whichever window has the focus, through a loop that translates them as a host
// application's does.

#include "framework_test.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <algorithm>
#include <cmath>
#include <memory>
#include <string>
#include <utility>
#include <vector>

using namespace vellum::view;

namespace {

struct Seen {
    UINT message;
    WPARAM wparam;
    bool operator==(const Seen& other) const {
        return message == other.message && wparam == other.wparam;
    }
};
std::vector<Seen> g_parent_keys;

LRESULT CALLBACK parent_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message >= WM_KEYFIRST && message <= WM_KEYLAST) {
        g_parent_keys.push_back({message, wparam});
        return 0;
    }
    return DefWindowProcW(hwnd, message, wparam, lparam);
}

void pump() {
    MSG message{};
    while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
}

struct HeldKeys {
    explicit HeldKeys(std::vector<BYTE> keys) {
        GetKeyboardState(before);
        BYTE now[256] = {};
        for (const BYTE key : keys) now[key] = 0x80;
        SetKeyboardState(now);
    }
    ~HeldKeys() { SetKeyboardState(before); }
    BYTE before[256] = {};
};

LPARAM key_lparam(WPARAM key, bool down) {
    const LPARAM scan = static_cast<LPARAM>(MapVirtualKeyW(static_cast<UINT>(key), MAPVK_VK_TO_VSC));
    return 1 | (scan << 16) | (down ? 0 : LPARAM{0xC0000000});
}

// One press and release at the focused window.
void type(WPARAM key) {
    PostMessageW(GetFocus(), WM_KEYDOWN, key, key_lparam(key, true));
    pump();
    PostMessageW(GetFocus(), WM_KEYUP, key, key_lparam(key, false));
    pump();
}

struct Editor {
    HWND parent = nullptr;
    HWND sibling = nullptr;  // a control of the host application
    HWND child = nullptr;
    View root;
    TextEditor* field = nullptr;
    ComboBox* combo = nullptr;
    std::unique_ptr<PluginViewHost> host;

    explicit Editor(PluginViewHost::Options::Keyboard keyboard =
                        PluginViewHost::Options::Keyboard::shared_with_host) {
        static const ATOM atom = [] {
            WNDCLASSW wc{};
            wc.lpfnWndProc = parent_proc;
            wc.hInstance = GetModuleHandleW(nullptr);
            wc.lpszClassName = L"VellumEditorKeyboardTestParent";
            return RegisterClassW(&wc);
        }();
        (void)atom;
        parent = CreateWindowExW(0, L"VellumEditorKeyboardTestParent", L"editor parent",
                                 WS_OVERLAPPEDWINDOW | WS_VISIBLE, 40, 40, 900, 700, nullptr,
                                 nullptr, GetModuleHandleW(nullptr), nullptr);
        sibling = CreateWindowExW(0, L"BUTTON", L"transport", WS_CHILD | WS_VISIBLE, 500, 400, 80,
                                  24, parent, nullptr, GetModuleHandleW(nullptr), nullptr);
        root.set_bounds({0, 0, 400, 300});
        auto text = std::make_unique<TextEditor>();
        field = text.get();
        field->set_bounds({10, 10, 150, 30});
        root.add_child(std::move(text));
        auto menu = std::make_unique<ComboBox>();
        combo = menu.get();
        combo->set_bounds({200, 10, 120, 24});
        combo->set_items({"one", "two", "three"});
        root.add_child(std::move(menu));
        PluginViewHost::Options options;
        options.size = {400, 300};
        options.keyboard = keyboard;
        host = PluginViewHost::create(root, options);
        host->set_scale_factor(1.0f);
        host->attach_to_parent(parent);
        child = static_cast<HWND>(host->native_handle());
        SetFocus(parent);
        pump();
        g_parent_keys.clear();
    }
    ~Editor() {
        host.reset();
        DestroyWindow(parent);
        pump();
    }
    void click(int x, int y) {
        PostMessageW(child, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(x, y));
        PostMessageW(child, WM_LBUTTONUP, 0, MAKELPARAM(x, y));
        pump();
    }
    void click_field() { click(40, 25); }
    void click_nothing() { click(350, 280); }
    static int count(UINT message, WPARAM wparam) {
        const Seen wanted{message, wparam};
        return static_cast<int>(
            std::count(g_parent_keys.begin(), g_parent_keys.end(), wanted));
    }
};

FRAMEWORK_TEST(a_click_on_no_field_leaves_the_keyboard_alone) {
    Editor e;
    CHECK(GetFocus() == e.parent);
    e.click_nothing();
    CHECK(GetFocus() == e.parent);
    type(VK_SPACE);
    CHECK(Editor::count(WM_KEYDOWN, VK_SPACE) == 1);
}

FRAMEWORK_TEST(a_text_field_takes_the_keyboard_and_its_text) {
    Editor e;
    e.click_field();
    CHECK(GetFocus() == e.child);
    CHECK((SendMessageW(e.child, WM_GETDLGCODE, 0, 0) & DLGC_WANTALLKEYS) != 0);
    type('A');
    type(VK_SPACE);
    type('B');
    CHECK(e.field->text() == "a b");
    type(VK_BACK);
    CHECK(e.field->text() == "a ");
    CHECK(g_parent_keys.empty());
}

FRAMEWORK_TEST(keys_queued_together_keep_their_text_and_its_order) {
    Editor e;
    e.click_field();
    // All queued before the first is translated, as after a busy moment.
    const auto type_at_once = [&](const std::vector<WPARAM>& keys) {
        for (const WPARAM key : keys) PostMessageW(e.child, WM_KEYDOWN, key, key_lparam(key, true));
        for (const WPARAM key : keys) PostMessageW(e.child, WM_KEYUP, key, key_lparam(key, false));
        pump();
    };
    // Backspace has to find the A that was typed before it.
    type_at_once({'A', VK_BACK});
    CHECK(e.field->text().empty());
    type_at_once({'A', VK_F5, 'B', 'C'});
    CHECK(e.field->text() == "abc");
    CHECK(Editor::count(WM_KEYDOWN, VK_F5) == 1);
    CHECK(Editor::count(WM_KEYDOWN, 'A') == 0);
}

FRAMEWORK_TEST(text_from_elsewhere_keeps_its_place_among_typed_text) {
    Editor e;
    e.click_field();
    // Handles one press while other text is queued before and after its own.
    const auto press = [&](WPARAM key, wchar_t before, wchar_t after) {
        const MSG message{e.child, WM_KEYDOWN, key, key_lparam(key, true), GetTickCount(), {0, 0}};
        if (before) PostMessageW(e.child, WM_CHAR, before, 1);
        TranslateMessage(&message);
        if (after) PostMessageW(e.child, WM_CHAR, after, 1);
        DispatchMessageW(&message);
    };
    press('A', 0, L'1');
    press('B', L'2', L'3');
    pump();
    CHECK(e.field->text() == "a12b3");
    // A key that is not text drops nothing of the others.
    press(VK_F5, L'4', L'5');
    pump();
    CHECK(e.field->text() == "a12b345");
}

FRAMEWORK_TEST(one_message_can_stand_for_several_characters) {
    Editor e;
    e.click_field();
    PostMessageW(e.child, WM_CHAR, L'x', 3);
    pump();
    CHECK(e.field->text() == "xxx");
    // A held key whose repeats Windows has put into one message.
    PostMessageW(e.child, WM_KEYDOWN, 'A', key_lparam('A', true) + 1);
    pump();
    PostMessageW(e.child, WM_KEYUP, 'A', key_lparam('A', false));
    pump();
    CHECK(e.field->text() == "xxxaa");
}

FRAMEWORK_TEST(text_sent_without_a_key_is_inserted_after_a_key_that_was_not_text) {
    Editor e;
    e.click_field();
    type(VK_F5);
    PostMessageW(e.child, WM_CHAR, L'x', 1);
    pump();
    CHECK(e.field->text() == "x");
}

FRAMEWORK_TEST(control_chords_are_commands_of_the_field_or_go_to_the_parent) {
    Editor e;
    e.click_field();
    type('A');
    type('B');
    {
        const HeldKeys control({VK_CONTROL, VK_LCONTROL});
        type('A');
        CHECK(g_parent_keys.empty());
        type('Q');
    }
    CHECK(Editor::count(WM_KEYDOWN, 'Q') == 1);
    CHECK(Editor::count(WM_KEYUP, 'Q') == 1);
    // Everything is selected, so the next character replaces it.
    type('X');
    CHECK(e.field->text() == "x");
}

FRAMEWORK_TEST(a_key_the_field_cannot_use_reaches_the_parent_once) {
    Editor e;
    e.click_field();
    type(VK_F5);
    CHECK(Editor::count(WM_KEYDOWN, VK_F5) == 1);
    CHECK(Editor::count(WM_KEYUP, VK_F5) == 1);
    CHECK(GetFocus() == e.child);
    CHECK(e.field->text().empty());
}

FRAMEWORK_TEST(the_keyboard_returns_to_the_window_that_had_it) {
    Editor e;
    SetFocus(e.sibling);
    e.click_field();
    CHECK(GetFocus() == e.child);
    e.click_nothing();
    CHECK(GetFocus() == e.sibling);

    // That window may be gone by then.
    e.click_field();
    CHECK(GetFocus() == e.child);
    DestroyWindow(e.sibling);
    e.click_nothing();
    CHECK(GetFocus() == e.parent);
}

FRAMEWORK_TEST(an_open_menu_keeps_the_arrows_and_hands_on_space) {
    Editor e;
    e.click(220, 22);
    float x = 0, y = 0, w = 0, h = 0;
    CHECK(e.combo->dropdown_window_rect(x, y, w, h));
    CHECK(GetFocus() == e.child);
    type(VK_DOWN);
    CHECK(Editor::count(WM_KEYDOWN, VK_DOWN) == 0);
    type(VK_SPACE);
    CHECK(Editor::count(WM_KEYDOWN, VK_SPACE) == 1);
    // The parent's loop makes the character, once.
    CHECK(Editor::count(WM_CHAR, L' ') == 1);
    CHECK(Editor::count(WM_KEYUP, VK_SPACE) == 1);
    type(VK_ESCAPE);
    CHECK(!e.combo->dropdown_window_rect(x, y, w, h));
    CHECK(GetFocus() == e.parent);
}

FRAMEWORK_TEST(input_method_and_supplementary_characters_are_inserted) {
    Editor e;
    e.click_field();
    PostMessageW(e.child, WM_KEYDOWN, VK_PROCESSKEY, 1);
    PostMessageW(e.child, WM_CHAR, 0x3042, 1);
    PostMessageW(e.child, WM_CHAR, 0xD83D, 1);
    PostMessageW(e.child, WM_CHAR, 0xDE00, 1);
    pump();
    CHECK(e.field->text() == "\xE3\x81\x82\xF0\x9F\x98\x80");
}

FRAMEWORK_TEST(a_key_the_input_method_took_does_not_reach_the_parent) {
    Editor e;
    e.click_field();
    for (const WPARAM key : {WPARAM{'A'}, WPARAM{VK_LEFT}, WPARAM{VK_SHIFT}}) {
        SendMessageW(e.child, WM_KEYDOWN, VK_PROCESSKEY, key_lparam(key, true));
        SendMessageW(e.child, WM_KEYUP, key, key_lparam(key, false));
        pump();
        CHECK(g_parent_keys.empty());
    }
    // The next press of the same key is an ordinary one again.
    type(VK_F5);
    SendMessageW(e.child, WM_KEYDOWN, VK_PROCESSKEY, key_lparam(VK_F5, true));
    SendMessageW(e.child, WM_KEYUP, VK_F5, key_lparam(VK_F5, false));
    type(VK_F5);
    CHECK(Editor::count(WM_KEYDOWN, VK_F5) == 2);
    CHECK(Editor::count(WM_KEYUP, VK_F5) == 2);
}

FRAMEWORK_TEST(alt_gr_types_a_character) {
    Editor e;
    e.click_field();
    {
        const HeldKeys alt_gr({VK_CONTROL, VK_LCONTROL, VK_MENU, VK_RMENU});
        // The character a German layout makes; the runner's layout has none.
        SendMessageW(e.child, WM_KEYDOWN, 'Q', key_lparam('Q', true));
        SendMessageW(e.child, WM_CHAR, L'@', key_lparam('Q', true));
        SendMessageW(e.child, WM_KEYUP, 'Q', key_lparam('Q', false));
    }
    pump();
    CHECK(e.field->text() == "@");
    CHECK(g_parent_keys.empty());
}

FRAMEWORK_TEST(the_field_ends_when_another_window_takes_the_keyboard) {
    Editor e;
    e.click_field();
    type('A');
    SetFocus(e.sibling);
    pump();
    CHECK(GetFocus() == e.sibling);
    CHECK(!e.field->has_focus());
    e.click_nothing();
    CHECK(GetFocus() == e.sibling);
}

FRAMEWORK_TEST(a_release_goes_where_its_press_went) {
    Editor e;
    e.click_field();
    // Pressed before the editor had the keyboard.
    SendMessageW(e.child, WM_KEYUP, VK_SPACE, key_lparam(VK_SPACE, false));
    pump();
    CHECK(Editor::count(WM_KEYUP, VK_SPACE) == 1);
    g_parent_keys.clear();
    SendMessageW(e.child, WM_KEYDOWN, 'A', key_lparam('A', true));
    SendMessageW(e.child, WM_KEYUP, 'A', key_lparam('A', false));
    pump();
    CHECK(g_parent_keys.empty());
}

FRAMEWORK_TEST(modifier_keys_reach_the_parent_too) {
    Editor e;
    e.click_field();
    type(VK_SHIFT);
    CHECK(Editor::count(WM_KEYDOWN, VK_SHIFT) == 1);
    CHECK(Editor::count(WM_KEYUP, VK_SHIFT) == 1);
}

FRAMEWORK_TEST(a_detached_or_closed_editor_gives_the_keyboard_back) {
    Editor e;
    e.click_field();
    CHECK(GetFocus() == e.child);
    e.host->detach();
    CHECK(GetFocus() == e.parent);
    CHECK(!e.field->has_focus());
    e.host->attach_to_parent(e.parent);
    e.click_field();
    CHECK(GetFocus() == e.child);
    e.host.reset();
    CHECK(GetFocus() == e.parent);
}

FRAMEWORK_TEST(a_key_may_close_the_editor) {
    Editor e;
    e.root.on_global_key = [&](const KeyEvent&) {
        e.host.reset();
        return true;
    };
    e.click_field();
    type(VK_F5);
    CHECK(!IsWindow(e.child));
}

FRAMEWORK_TEST(an_editor_that_owns_the_keyboard_keeps_plain_keys) {
    Editor e(PluginViewHost::Options::Keyboard::owned);
    int hook = 0;
    e.root.on_global_key = [&](const KeyEvent& key) {
        hook += key.is_down ? 1 : 0;
        return false;
    };
    e.click_nothing();
    CHECK(GetFocus() == e.child);
    type(VK_SPACE);
    CHECK(hook == 1);
    CHECK(g_parent_keys.empty());
}

}  // namespace

int main() { return framework_test::run_all(); }
