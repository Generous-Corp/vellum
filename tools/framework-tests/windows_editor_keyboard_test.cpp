// The Windows editor window's keyboard, driven with real key messages to
// whichever window has the focus, through a loop that translates them as a host
// application's does.

#include "framework_test.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <imm.h>
#if __has_include(<immdev.h>)
#include <immdev.h>
#define VELLUM_TEST_HAS_IMMDEV 1
#endif

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#if defined(_MSC_VER)
#pragma comment(lib, "imm32")
#endif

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

// The window's input-method context; one of the test's own on a desktop that
// gives its windows none.
struct InputContext {
    explicit InputContext(HWND w) : window(w), context(ImmGetContext(w)) {
        if (context) return;
        own = ImmCreateContext();
        if (!own) return;
        ImmAssociateContext(window, own);
        context = ImmGetContext(window);
    }
    ~InputContext() {
        if (context) ImmReleaseContext(window, context);
        if (!own) return;
        ImmAssociateContext(window, nullptr);
        ImmDestroyContext(own);
    }
    HWND window;
    HIMC context;
    HIMC own = nullptr;
};

// Puts strings where an input method puts them. Returns whether Windows then
// reports them to the window.
bool put_strings(HIMC context, const std::wstring& composing, const std::wstring& committed) {
#ifdef VELLUM_TEST_HAS_IMMDEV
    auto* input = ImmLockIMC(context);
    if (!input) return false;
    const auto composing_bytes = static_cast<DWORD>(composing.size() * sizeof(wchar_t));
    const auto committed_bytes = static_cast<DWORD>(committed.size() * sizeof(wchar_t));
    const DWORD size = sizeof(COMPOSITIONSTRING) + composing_bytes + committed_bytes;
    HIMCC memory = input->hCompStr ? ImmReSizeIMCC(input->hCompStr, size) : ImmCreateIMCC(size);
    if (memory) {
        input->hCompStr = memory;
        if (auto* strings = static_cast<COMPOSITIONSTRING*>(ImmLockIMCC(memory))) {
            std::memset(strings, 0, size);
            strings->dwSize = size;
            strings->dwCompStrOffset = sizeof(COMPOSITIONSTRING);
            strings->dwCompStrLen = static_cast<DWORD>(composing.size());
            strings->dwCursorPos = static_cast<DWORD>(composing.size());
            strings->dwResultStrOffset = sizeof(COMPOSITIONSTRING) + composing_bytes;
            strings->dwResultStrLen = static_cast<DWORD>(committed.size());
            auto* bytes = reinterpret_cast<char*>(strings);
            std::memcpy(bytes + strings->dwCompStrOffset, composing.data(), composing_bytes);
            std::memcpy(bytes + strings->dwResultStrOffset, committed.data(), committed_bytes);
            ImmUnlockIMCC(memory);
        }
    }
    ImmUnlockIMC(context);
    const auto reported = [&](DWORD which, const std::wstring& expected) {
        std::wstring read(expected.size() + 1, L'\0');
        const LONG bytes = ImmGetCompositionStringW(
            context, which, read.data(), static_cast<DWORD>(read.size() * sizeof(wchar_t)));
        read.resize(expected.size());
        return bytes == static_cast<LONG>(expected.size() * sizeof(wchar_t)) && read == expected;
    };
    return memory && reported(GCS_COMPSTR, composing) && reported(GCS_RESULTSTR, committed);
#else
    (void)context;
    (void)composing;
    (void)committed;
    return false;
#endif
}

FRAMEWORK_TEST(a_composition_message_without_strings_cancels_the_text) {
    Editor e;
    e.click_field();
    SendMessageW(e.child, WM_IME_STARTCOMPOSITION, 0, 0);
    e.field->set_marked_text_utf16("draft", 5, 0);
    SendMessageW(e.child, WM_IME_COMPOSITION, 0, 0);
    CHECK(!e.field->has_marked_text());
    CHECK(e.field->text().empty());
}

FRAMEWORK_TEST(composition_messages_show_and_commit_the_input_methods_strings) {
    Editor e;
    e.click_field();
    const InputContext input(e.child);
    CHECK(input.context != nullptr);
    if (!input.context) return;
    SendMessageW(e.child, WM_IME_STARTCOMPOSITION, 0, 0);
    if (!put_strings(input.context, L"\uD55C", L"")) {
        framework_test::skip_case("Windows reports no strings for this input context");
        return;
    }
    SendMessageW(e.child, WM_IME_COMPOSITION, 0, GCS_COMPSTR | GCS_CURSORPOS);
    CHECK(e.field->has_marked_text());
    CHECK(e.field->text() == "\xED\x95\x9C");
    // One character beyond the first 65536, and the next one already begun.
    CHECK(put_strings(input.context, L"\uAE00", L"\uD55C\U0001D11E"));
    SendMessageW(e.child, WM_IME_COMPOSITION, 0, GCS_RESULTSTR | GCS_COMPSTR | GCS_CURSORPOS);
    CHECK(e.field->text() == "\xED\x95\x9C\xF0\x9D\x84\x9E\xEA\xB8\x80");
    CHECK(e.field->has_marked_text());
    SendMessageW(e.child, WM_IME_ENDCOMPOSITION, 0, 0);
    CHECK(e.field->text() == "\xED\x95\x9C\xF0\x9D\x84\x9E");
    CHECK(!e.field->has_marked_text());
}

// Text composed at the end; then the user clicks at the start of the same field.
FRAMEWORK_TEST(a_click_in_the_field_keeps_the_composed_text_and_ends_the_composition) {
    Editor e;
    e.field->set_text("ab");
    e.click_field();
    e.field->set_caret_pos(2);
    SendMessageW(e.child, WM_IME_STARTCOMPOSITION, 0, 0);
    e.field->set_marked_text_utf16("\xED\x95\x9C", 1, 0);
    CHECK(e.field->text() == "ab\xED\x95\x9C");
    e.click(12, 25);
    CHECK(!e.field->has_marked_text());
    CHECK(e.field->text() == "ab\xED\x95\x9C");
    // The next message of the old composition changes nothing.
    SendMessageW(e.child, WM_IME_COMPOSITION, 0, 0);
    CHECK(e.field->text() == "ab\xED\x95\x9C");
}

FRAMEWORK_TEST(a_composition_in_a_field_ends_with_the_input_methods_word) {
    Editor e;
    e.click_field();
    CHECK(GetFocus() == e.child);
    SendMessageW(e.child, WM_IME_STARTCOMPOSITION, 0, 0);
    e.field->set_marked_text_utf16("draft", 5, 0);
    CHECK(e.field->has_marked_text());
    SendMessageW(e.child, WM_IME_ENDCOMPOSITION, 0, 0);
    CHECK(!e.field->has_marked_text());
    CHECK(e.field->text().empty());
}

FRAMEWORK_TEST(composed_text_stays_when_the_keyboard_leaves) {
    Editor e;
    e.click_field();
    SendMessageW(e.child, WM_IME_STARTCOMPOSITION, 0, 0);
    e.field->set_marked_text_utf16("draft", 5, 0);
    SetFocus(e.sibling);
    CHECK(!e.field->has_marked_text());
    CHECK(e.field->text() == "draft");
}

FRAMEWORK_TEST(composed_text_stays_when_its_editor_closes) {
    Editor e;
    e.click_field();
    SendMessageW(e.child, WM_IME_STARTCOMPOSITION, 0, 0);
    e.field->set_marked_text_utf16("draft", 5, 0);
    e.host.reset();
    CHECK(!e.field->has_marked_text());
    CHECK(e.field->text() == "draft");
}

FRAMEWORK_TEST(the_candidate_list_goes_below_the_painted_caret) {
    Editor e;
    e.host->set_scale_factor(1.5f);
    e.host->set_design_viewport(200, 150);  // drawn at twice its size
    // A design viewport lays its root out, so the field needs a place in it.
    e.field->set_position(View::Position::absolute);
    e.field->set_left(20);
    e.field->set_top(40);
    e.field->flex().preferred_width = 150;
    e.field->flex().preferred_height = 30;
    e.field->set_text("abc");
    // Posted mouse messages come before the paint that would do this.
    e.root.layout_children();
    CHECK(e.field->bounds().x == 20 && e.field->bounds().y == 40);
    // 30, 55 in the design is 60, 110 in the window and 90, 165 in pixels.
    e.click(90, 165);
    CHECK(GetFocus() == e.child);
    const InputContext input(e.child);
    HIMC context = input.context;
    CHECK(context != nullptr);
    if (!context) return;
    SendMessageW(e.child, WM_IME_STARTCOMPOSITION, 0, 0);
    CANDIDATEFORM form{};
    form.dwIndex = 0;
    CHECK(ImmGetCandidateWindow(context, 0, &form));
    CHECK(e.field->bounds().x == 20 && e.field->bounds().y == 40);
    const Rect caret = e.field->caret_rect();
    const auto within_a_pixel = [](LONG at, float expected) { return std::abs(at - expected) <= 1.0f; };
    CHECK(form.dwStyle == CFS_EXCLUDE);
    CHECK(within_a_pixel(form.ptCurrentPos.x, 3 * (20 + caret.x)));
    CHECK(within_a_pixel(form.ptCurrentPos.y, 3 * (40 + caret.y + caret.height)));
    CHECK(within_a_pixel(form.rcArea.top, 3 * (40 + caret.y)));
}

}  // namespace

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
