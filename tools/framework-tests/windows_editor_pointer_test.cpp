// The Windows editor window's pointer handling, driven the way a host
// application drives it: real messages to the child window inside a parent
// window, at 100% and 150% scale. Clicks are posted and pumped so they carry
// their own message times; the rest is sent, so a pointer that happens to be
// elsewhere on the test machine's desktop cannot interleave.

#include "framework_test.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <cmath>
#include <cstdint>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

using namespace vellum::view;

namespace {

constexpr float kScales[] = {1.0f, 1.5f};

class Pad : public View {
public:
    void on_mouse_event(const MouseEvent& event) override { events.push_back(event); }
    void on_mouse_cancel(Point) override {
        ++cancels;
        if (on_cancel) on_cancel();
    }
    int count(MousePhase phase) const {
        int found = 0;
        for (const auto& event : events) found += event.phase == phase ? 1 : 0;
        return found;
    }
    std::vector<MouseEvent> events;
    int cancels = 0;
    std::function<void()> on_cancel;
};

template <typename T>
T* add(View& parent, Rect bounds) {
    auto child = std::make_unique<T>();
    T* raw = child.get();
    raw->set_bounds(bounds);
    parent.add_child(std::move(child));
    return raw;
}

// A 400x300 editor inside a parent window, with a pad at (100, 50) to
// (150, 100). At 150% the pad covers native pixels (150, 75) to (225, 150).
struct Editor {
    HWND parent = nullptr;
    HWND child = nullptr;
    View root;
    Pad* pad = nullptr;
    std::unique_ptr<PluginViewHost> host;
    float scale = 1.0f;

    explicit Editor(float editor_scale) : scale(editor_scale) {
        parent = CreateWindowExW(0, L"STATIC", L"editor parent", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                 40, 40, 900, 700, nullptr, nullptr, GetModuleHandleW(nullptr),
                                 nullptr);
        root.set_bounds({0, 0, 400, 300});
        pad = add<Pad>(root, {100, 50, 50, 50});
        PluginViewHost::Options options;
        options.size = {400, 300};
        host = PluginViewHost::create(root, options);
        host->set_scale_factor(scale);
        host->attach_to_parent(parent);
        child = static_cast<HWND>(host->native_handle());
        pump();
        pad->events.clear();
    }
    ~Editor() {
        host.reset();
        DestroyWindow(parent);
        pump();
    }

    static void pump() {
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    LPARAM at(float x, float y) const {
        return MAKELPARAM(static_cast<short>(std::lround(x * scale)),
                          static_cast<short>(std::lround(y * scale)));
    }
    void send(UINT message, WPARAM wparam, float x, float y) const {
        SendMessageW(child, message, wparam, at(x, y));
    }
    void click(float x, float y) const {
        PostMessageW(child, WM_LBUTTONDOWN, MK_LBUTTON, at(x, y));
        PostMessageW(child, WM_LBUTTONUP, 0, at(x, y));
        pump();
    }
};

// IDC_* are narrow resource names in a build without UNICODE.
template <typename Name>
HCURSOR system_cursor(Name name) {
    return LoadCursorW(nullptr, reinterpret_cast<LPCWSTR>(name));
}

bool near_point(Point point, float x, float y) {
    return std::abs(point.x - x) < 0.51f && std::abs(point.y - y) < 0.51f;
}

HMODULE module_of(ULONG_PTR address) {
    HMODULE module = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                           GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCWSTR>(address), &module);
    return module;
}

// Every plug-in with an editor brings its own copy of this code. The window
// class belongs to the copy that made the window and goes with its last editor.
FRAMEWORK_TEST(the_window_class_belongs_to_the_module_that_runs_its_messages) {
    // What an older copy left behind under the name they all used to share.
    WNDCLASSW taken{};
    taken.lpfnWndProc = DefWindowProcW;
    taken.hInstance = GetModuleHandleW(nullptr);
    taken.lpszClassName = L"VellumPluginEditorHostWin32";
    CHECK(RegisterClassW(&taken) != 0);
    wchar_t name[96]{};
    HMODULE module = nullptr;
    WNDCLASSW found{};
    {
        Editor first(1.0f);
        first.click(110, 60);
        CHECK(first.pad->count(MousePhase::press) == 1);
        module = reinterpret_cast<HMODULE>(GetClassLongPtrW(first.child, GCLP_HMODULE));
        CHECK(module != nullptr);
        CHECK(module == module_of(GetClassLongPtrW(first.child, GCLP_WNDPROC)));
        GetClassNameW(first.child, name, 96);
        CHECK(std::wstring(name).find(std::to_wstring(reinterpret_cast<std::uintptr_t>(module))) !=
              std::wstring::npos);
        { Editor second(1.0f); }
        CHECK(GetClassInfoW(module, name, &found));
        first.click(110, 60);
        CHECK(first.pad->count(MousePhase::press) == 2);
    }
    CHECK(!GetClassInfoW(module, name, &found));
    // And an editor opened after that registers it again.
    Editor later(1.0f);
    CHECK(later.child != nullptr);
    CHECK(GetClassInfoW(module, name, &found));
    UnregisterClassW(L"VellumPluginEditorHostWin32", GetModuleHandleW(nullptr));
}

// The last editor goes while Windows is still destroying its window, or from
// one of its own frames. The next one gets a window all the same.
FRAMEWORK_TEST(an_editor_opens_after_the_last_one_closed_inside_its_own_call) {
    const auto opens_and_works = [] {
        Editor next(1.0f);
        CHECK(next.child != nullptr);
        next.click(110, 60);
        CHECK(next.pad->count(MousePhase::press) == 1);
    };
    for (const bool at_once : {false, true}) {
        Editor e(1.0f);
        e.send(WM_LBUTTONDOWN, MK_LBUTTON, 110, 60);
        bool opened_inside = false;
        e.pad->on_cancel = [&] {
            if (!e.host) return;
            if (at_once) e.host.reset();
            else PluginViewHost::close(std::move(e.host));
            // The window that is going still holds the class.
            opens_and_works();
            opened_inside = true;
        };
        DestroyWindow(e.parent);
        CHECK(opened_inside);
        CHECK(e.host == nullptr);
        CHECK(!IsWindow(e.child));
        opens_and_works();
    }
    {
        Editor e(1.0f);
        e.host->set_idle_callback([&] { PluginViewHost::close(std::move(e.host)); });
        const ULONGLONG end = GetTickCount64() + 5000;
        while (e.host && GetTickCount64() < end) {
            Editor::pump();
            Sleep(1);
        }
        CHECK(e.host == nullptr);
        CHECK(!IsWindow(e.child));
        opens_and_works();
    }
}

FRAMEWORK_TEST(the_window_has_the_scaled_size_and_the_api_the_logical_one) {
    for (const float scale : kScales) {
        Editor e(scale);
        RECT client{};
        GetClientRect(e.child, &client);
        CHECK(client.right == std::lround(400 * scale));
        CHECK(client.bottom == std::lround(300 * scale));
        CHECK(e.host->get_size().width == 400);
        CHECK(e.host->scale_factor() == scale);
    }
}

FRAMEWORK_TEST(only_a_resize_from_outside_is_reported_and_in_logical_units) {
    for (const float scale : kScales) {
        Editor e(scale);
        std::vector<std::pair<uint32_t, uint32_t>> reported;
        e.host->set_resize_callback([&](uint32_t w, uint32_t h) { reported.emplace_back(w, h); });
        e.host->set_size(200, 100);
        Editor::pump();
        CHECK(reported.empty());
        SetWindowPos(e.child, nullptr, 0, 0, static_cast<int>(300 * scale),
                     static_cast<int>(240 * scale), SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
        Editor::pump();
        CHECK(reported.size() == 1);
        CHECK(!reported.empty() && reported.back() == std::make_pair(300u, 240u));
        CHECK(e.host->get_size().width == 300);
    }
}

FRAMEWORK_TEST(a_click_reaches_the_control_under_it) {
    for (const float scale : kScales) {
        Editor e(scale);
        int clicks = 0;
        e.pad->on_click = [&] { ++clicks; };
        e.click(120, 70);
        CHECK(clicks == 1);
        CHECK(e.pad->count(MousePhase::press) == 1);
        CHECK(e.pad->count(MousePhase::release) == 1);
        CHECK(!e.pad->events.empty() && near_point(e.pad->events.front().window_position, 120, 70));
        CHECK(!e.pad->events.empty() && near_point(e.pad->events.front().position, 20, 20));
        CHECK(GetCapture() != e.child);
        // Just past the pad's right edge.
        e.click(152, 70);
        CHECK(clicks == 1);
    }
}

FRAMEWORK_TEST(a_click_follows_the_design_viewport) {
    for (const float scale : kScales) {
        Editor e(scale);
        int clicks = 0;
        e.pad->on_click = [&] { ++clicks; };
        // A design viewport lays its root out, so the pad needs a place in it.
        e.pad->set_position(View::Position::absolute);
        e.pad->set_left(100);
        e.pad->set_top(50);
        e.pad->flex().preferred_width = 50;
        e.pad->flex().preferred_height = 50;
        // 200x150 design units fill the 400x300 window, so the pad doubles.
        e.host->set_design_viewport(200, 150);
        e.click(290, 190);
        CHECK(clicks == 1);
        e.click(120, 70);
        CHECK(clicks == 1);
    }
}

FRAMEWORK_TEST(a_drag_goes_on_outside_the_window) {
    for (const float scale : kScales) {
        Editor e(scale);
        int clicks = 0;
        e.pad->on_click = [&] { ++clicks; };
        e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
        CHECK(GetCapture() == e.child);
        e.send(WM_MOUSEMOVE, MK_LBUTTON, -30, -20);
        CHECK(e.pad->count(MousePhase::drag) == 1);
        CHECK(!e.pad->events.empty() && near_point(e.pad->events.back().window_position, -30, -20));
        // A leave during the drag does not end it.
        SendMessageW(e.child, WM_MOUSELEAVE, 0, 0);
        e.send(WM_MOUSEMOVE, MK_LBUTTON, 500, 320);
        CHECK(e.pad->count(MousePhase::drag) == 2);
        e.send(WM_LBUTTONUP, 0, 500, 320);
        CHECK(e.pad->count(MousePhase::release) == 1);
        CHECK(e.pad->cancels == 0);
        CHECK(clicks == 0);
        CHECK(GetCapture() != e.child);
        CHECK(!e.pad->is_hovered());
    }
}

FRAMEWORK_TEST(a_drag_ends_without_a_click_when_the_capture_is_lost) {
    Editor e(1.0f);
    int clicks = 0;
    e.pad->on_click = [&] { ++clicks; };
    e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
    CHECK(GetCapture() == e.child);
    SetCapture(e.parent);
    CHECK(e.pad->cancels == 1);
    CHECK(GetCapture() == e.parent);
    ReleaseCapture();
    e.send(WM_LBUTTONUP, 0, 120, 70);
    CHECK(clicks == 0);
    CHECK(e.pad->cancels == 1);
}

FRAMEWORK_TEST(a_release_the_window_never_saw_ends_the_drag) {
    Editor e(1.0f);
    e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
    e.send(WM_MOUSEMOVE, 0, 125, 70);
    CHECK(e.pad->cancels == 1);
    CHECK(e.pad->count(MousePhase::drag) == 0);
    CHECK(GetCapture() != e.child);
}

FRAMEWORK_TEST(a_second_click_soon_after_is_a_double_click) {
    Editor e(1.0f);
    e.click(120, 70);
    e.click(120, 70);
    std::vector<int> counts;
    for (const auto& event : e.pad->events)
        if (event.phase == MousePhase::press) counts.push_back(event.click_count);
    CHECK((counts == std::vector<int>{1, 2}));
}

FRAMEWORK_TEST(a_right_click_opens_the_context_menu) {
    for (const float scale : kScales) {
        Editor e(scale);
        std::vector<Point> menus;
        int clicks = 0;
        e.pad->on_click = [&] { ++clicks; };
        e.pad->on_context_menu = [&](Point point) { menus.push_back(point); };
        e.send(WM_RBUTTONDOWN, MK_RBUTTON, 120, 70);
        e.send(WM_RBUTTONUP, 0, 120, 70);
        CHECK(menus.size() == 1);
        CHECK(!menus.empty() && near_point(menus.front(), 20, 20));
        CHECK(clicks == 0);
        CHECK(GetCapture() != e.child);
    }
}

FRAMEWORK_TEST(the_wheel_reports_lines_on_both_axes_where_the_pointer_is) {
    for (const float scale : kScales) {
        Editor e(scale);
        POINT screen{static_cast<LONG>(std::lround(120 * scale)),
                     static_cast<LONG>(std::lround(70 * scale))};
        ClientToScreen(e.child, &screen);
        const LPARAM where = MAKELPARAM(static_cast<short>(screen.x), static_cast<short>(screen.y));
        SendMessageW(e.child, WM_MOUSEWHEEL, MAKEWPARAM(MK_CONTROL, -2 * WHEEL_DELTA), where);
        SendMessageW(e.child, WM_MOUSEHWHEEL, MAKEWPARAM(0, WHEEL_DELTA), where);
        std::vector<MouseEvent> wheels;
        for (const auto& event : e.pad->events)
            if (event.is_wheel) wheels.push_back(event);
        CHECK(wheels.size() == 2);
        if (wheels.size() != 2) continue;
        CHECK(wheels[0].scroll_delta_y == 2.0f && wheels[0].scroll_delta_x == 0.0f);
        CHECK(wheels[0].isCtrlDown());
        CHECK(!wheels[0].scroll_precise);
        CHECK(wheels[1].scroll_delta_x == 1.0f && wheels[1].scroll_delta_y == 0.0f);
    }
}

FRAMEWORK_TEST(a_dropdown_row_takes_the_click_over_the_control_behind_it) {
    for (const float scale : kScales) {
        Editor e(scale);
        auto* combo = add<ComboBox>(e.root, {200, 20, 120, 24});
        combo->set_items({"one", "two", "three"});
        auto* behind = add<Pad>(e.root, {200, 44, 120, 200});
        int behind_clicks = 0;
        behind->on_click = [&] { ++behind_clicks; };

        e.click(260, 32);
        float x = 0, y = 0, w = 0, h = 0;
        const bool open = combo->dropdown_window_rect(x, y, w, h);
        CHECK(open);
        if (!open) continue;
        e.click(x + w / 2, y + 24 * 1.5f);
        CHECK(combo->selected() == 1);
        CHECK(!combo->dropdown_window_rect(x, y, w, h));
        CHECK(behind->count(MousePhase::press) == 0);
        CHECK(behind_clicks == 0);

        // With the menu closed the same place belongs to the control.
        e.click(260, 100);
        CHECK(behind_clicks == 1);
    }
}

FRAMEWORK_TEST(the_cursor_is_the_one_of_the_control_under_the_pointer) {
    for (const float scale : kScales) {
        Editor e(scale);
        e.pad->set_cursor(View::CursorStyle::text);
        e.send(WM_MOUSEMOVE, 0, 120, 70);
        CHECK(e.pad->is_hovered());
        CHECK(GetCursor() == system_cursor(IDC_IBEAM));
        // Windows asks again on every move; the editor answers for itself.
        SetCursor(system_cursor(IDC_WAIT));
        const LPARAM hit = MAKELPARAM(HTCLIENT, WM_MOUSEMOVE);
        CHECK(SendMessageW(e.child, WM_SETCURSOR, reinterpret_cast<WPARAM>(e.child), hit) == TRUE);
        CHECK(GetCursor() == system_cursor(IDC_IBEAM));
        e.send(WM_MOUSEMOVE, 0, 20, 20);
        CHECK(GetCursor() == system_cursor(IDC_ARROW));
        CHECK(!e.pad->is_hovered());
    }
}

FRAMEWORK_TEST(hover_ends_when_the_pointer_leaves) {
    Editor e(1.0f);
    e.send(WM_MOUSEMOVE, 0, 120, 70);
    CHECK(e.pad->is_hovered());
    SendMessageW(e.child, WM_MOUSELEAVE, 0, 0);
    CHECK(!e.pad->is_hovered());
}

FRAMEWORK_TEST(a_detached_editor_is_hidden_and_drops_its_drag) {
    Editor e(1.0f);
    CHECK(IsWindowVisible(e.child));
    e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
    e.host->detach();
    CHECK(e.pad->cancels == 1);
    CHECK(GetCapture() != e.child);
    CHECK(!IsWindowVisible(e.child));
    e.host->attach_to_parent(e.parent);
    CHECK(IsWindowVisible(e.child));
    e.pad->events.clear();  // a cancel ends with a release of its own
    e.click(120, 70);
    CHECK(e.pad->count(MousePhase::release) == 1);
}

FRAMEWORK_TEST(a_control_held_while_the_editor_goes_away_hears_a_cancel) {
    {
        Editor e(1.0f);
        e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
        DestroyWindow(e.parent);
        CHECK(e.pad->cancels == 1);
        e.host.reset();
        CHECK(e.pad->cancels == 1);
    }
    Editor e(1.0f);
    e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
    e.host.reset();
    CHECK(e.pad->cancels == 1);
    CHECK(GetCapture() != e.child);
}

FRAMEWORK_TEST(a_resize_callback_that_throws_leaves_the_editor_working) {
    Editor e(1.0f);
    int calls = 0;
    e.host->set_resize_callback([&](uint32_t, uint32_t) {
        ++calls;
        throw std::runtime_error("resize");
    });
    SetWindowPos(e.child, nullptr, 0, 0, 300, 240, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE);
    CHECK(calls == 1);
    e.click(120, 70);
    CHECK(e.pad->count(MousePhase::release) == 1);
}

FRAMEWORK_TEST(a_click_may_close_the_editor) {
    Editor e(1.0f);
    int clicks = 0;
    e.pad->on_click = [&] {
        ++clicks;
        e.host.reset();
    };
    e.click(120, 70);
    CHECK(clicks == 1);
    CHECK(!IsWindow(e.child));
}

// A window of the host application that acts when the capture is taken from it.
struct CaptureOwner {
    explicit CaptureOwner(std::function<void()> on_loss) {
        hook() = std::move(on_loss);
        window = CreateWindowExW(0, L"STATIC", L"capture owner", WS_POPUP, 0, 0, 10, 10, nullptr,
                                 nullptr, GetModuleHandleW(nullptr), nullptr);
        SetWindowLongPtrW(window, GWLP_WNDPROC, reinterpret_cast<LONG_PTR>(&proc));
        SetCapture(window);
    }
    ~CaptureOwner() {
        hook() = nullptr;
        DestroyWindow(window);
    }
    static std::function<void()>& hook() {
        static std::function<void()> value;
        return value;
    }
    static LRESULT CALLBACK proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
        if (message == WM_CAPTURECHANGED)
            if (const auto act = std::exchange(hook(), nullptr)) act();
        return DefWindowProcW(hwnd, message, wparam, lparam);
    }
    HWND window = nullptr;
};

FRAMEWORK_TEST(the_window_that_loses_the_capture_may_detach_the_editor) {
    Editor e(1.0f);
    e.pad->set_cursor(View::CursorStyle::text);
    int losses = 0;
    const CaptureOwner owner([&] {
        ++losses;
        e.host->detach();
        SetCursor(system_cursor(IDC_WAIT));
    });
    e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
    CHECK(losses == 1);
    CHECK(e.pad->cancels == 1);
    CHECK(GetCapture() != e.child);
    // A detached editor shows nothing for the press any more.
    CHECK(GetCursor() == system_cursor(IDC_WAIT));
}

FRAMEWORK_TEST(the_window_that_loses_the_capture_may_close_the_editor) {
    Editor e(1.0f);
    int losses = 0;
    const CaptureOwner owner([&] {
        ++losses;
        e.host.reset();
    });
    e.send(WM_LBUTTONDOWN, MK_LBUTTON, 120, 70);
    CHECK(losses == 1);
    CHECK(!IsWindow(e.child));
    CHECK(GetCapture() != e.child);
}

FRAMEWORK_TEST(an_exception_from_a_control_ends_only_its_press) {
    Editor e(1.0f);
    int clicks = 0;
    e.pad->on_click = [&] {
        if (++clicks == 1) throw 1;
    };
    e.click(120, 70);
    CHECK(clicks == 1);
    CHECK(GetCapture() != e.child);
    e.click(130, 90);
    CHECK(clicks == 2);
}

}  // namespace

int main() {
    return framework_test::run_all();
}
