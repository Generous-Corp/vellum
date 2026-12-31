#include "framework_test.hpp"
#include <vellum/platform/popup_window.hpp>
#include <vellum/platform/win32_sane.hpp>
#include <commctrl.h>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <functional>
#include <memory>
#include <optional>
#include <vector>

using namespace vellum::platform;
namespace {
bool pump(const std::function<bool()>& done, int milliseconds = 1000) {
    const auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds(milliseconds);
    do {
        MSG msg{};
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        if (done()) return true;
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 5, QS_ALLINPUT);
    } while (std::chrono::steady_clock::now() < end);
    return done();
}
void settle() { pump([] { return false; }, 60); }
LRESULT CALLBACK count_clicks(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp, UINT_PTR, DWORD_PTR data) {
    if (msg == WM_LBUTTONDOWN) ++*reinterpret_cast<int*>(data);
    return DefSubclassProc(hwnd, msg, wp, lp);
}
LRESULT CALLBACK count_deactivations(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp, UINT_PTR,
                                     DWORD_PTR data) {
    if (msg == WM_ACTIVATEAPP && !wp) ++*reinterpret_cast<int*>(data);
    return DefSubclassProc(hwnd, msg, wp, lp);
}
// A STATIC control is transparent to the mouse, so the test's windows have a class of their own.
const wchar_t* plain_class() {
    static const ATOM registered = [] {
        WNDCLASSEXW cls{sizeof(cls)};
        cls.hInstance = GetModuleHandleW(nullptr);
        cls.lpfnWndProc = DefWindowProcW;
        cls.lpszClassName = L"VellumPopupTestWindow";
        return RegisterClassExW(&cls);
    }();
    CHECK(registered != 0);
    return L"VellumPopupTestWindow";
}
// Posted input reaches this thread's queue on every desktop. Injected input goes
// to whatever window the desktop has in front, which on a hosted machine can be
// another program's.
enum class Input { posted, injected };
void click(Input input, HWND hwnd, int x = 8, int y = 8) {
    POINT point{x, y};
    if (input == Input::posted) {
        HWND target = GetCapture() ? GetCapture() : hwnd;
        MapWindowPoints(hwnd, target, &point, 1);
        const LPARAM at = MAKELPARAM(static_cast<short>(point.x), static_cast<short>(point.y));
        CHECK(PostMessageW(target, WM_LBUTTONDOWN, MK_LBUTTON, at));
        CHECK(PostMessageW(target, WM_LBUTTONUP, 0, at));
    } else {
        ClientToScreen(hwnd, &point);
        CHECK(SetCursorPos(point.x, point.y));
        INPUT events[2]{};
        events[0].type = events[1].type = INPUT_MOUSE;
        events[0].mi.dwFlags = MOUSEEVENTF_LEFTDOWN;
        events[1].mi.dwFlags = MOUSEEVENTF_LEFTUP;
        CHECK(SendInput(2, events, sizeof(INPUT)) == 2);
    }
    settle();
}
void press(Input input, WORD key) {
    if (input == Input::posted) {
        CHECK(PostMessageW(GetFocus(), WM_KEYDOWN, key, 1));
        CHECK(PostMessageW(GetFocus(), WM_KEYUP, key, static_cast<LPARAM>(0xC0000001u)));
    } else {
        INPUT events[2]{};
        events[0].type = events[1].type = INPUT_KEYBOARD;
        events[0].ki.wVk = events[1].ki.wVk = key;
        events[1].ki.dwFlags = KEYEVENTF_KEYUP;
        CHECK(SendInput(2, events, sizeof(INPUT)) == 2);
    }
    settle();
}
struct Editor {
    MainThreadScope scope;
    HWND owner = CreateWindowExW(0, plain_class(), L"Popup test owner",
        WS_OVERLAPPEDWINDOW | WS_VISIBLE, 80, 80, 640, 480, nullptr, nullptr,
        GetModuleHandleW(nullptr), nullptr);
    HWND view = CreateWindowExW(0, plain_class(), L"Editor", WS_CHILD | WS_VISIBLE,
        20, 30, 500, 350, owner, nullptr, GetModuleHandleW(nullptr), nullptr);
    int clicks = 0, reports = 0;
    std::optional<PopupDismissReason> reason;
    std::unique_ptr<PopupWindow> popup;
    Editor() {
        CHECK(owner && view);
        SetWindowSubclass(owner, count_clicks, 1, reinterpret_cast<DWORD_PTR>(&clicks));
        SetForegroundWindow(owner);
        SetActiveWindow(owner);
        SetFocus(view);
        settle();
    }
    void open(bool keys = false) {
        PopupWindowOptions options;
        options.view = view;
        options.anchor = {40, 40, 80, 20};
        options.width = 160;
        options.height = 100;
        options.takes_key_focus = keys;
        popup = PopupWindow::open(scope, options, [&](auto why) { ++reports; reason = why; });
        CHECK(popup != nullptr);
    }
    ~Editor() { popup.reset(); if (IsWindow(owner)) DestroyWindow(owner); }
};
// Runs the case with posted input, and again with injected input where the
// desktop gives that to the test's own window.
template <typename Case> void with_input(Case run) {
    {
        Editor e;
        run(e, Input::posted);
    }
    Editor e;
    POINT corner{4, 4};
    ClientToScreen(e.owner, &corner);
    const HWND hit = WindowFromPoint(corner), front = GetForegroundWindow();
    if (GetAncestor(hit, GA_ROOT) == e.owner && front == e.owner) {
        run(e, Input::injected);
        return;
    }
    wchar_t hit_class[96]{}, front_class[96]{};
    GetClassNameW(hit, hit_class, 96);
    GetClassNameW(front, front_class, 96);
    std::printf("posted input only: the desktop has %ls in front and %ls under the click\n",
                front_class, hit_class);
}
void check_content(PopupWindow& popup) {
    RECT outer{}, child{};
    CHECK(GetClientRect(static_cast<HWND>(popup.native_window()), &outer));
    CHECK(GetClientRect(static_cast<HWND>(popup.content_view()), &child));
    CHECK(child.right == outer.right && child.bottom == outer.bottom);
    CHECK(child.right > 0 && child.bottom > 0);
}
FRAMEWORK_TEST(opens_at_anchor_sizes_content_and_tracks_owner) {
    Editor e;
    e.open();
    if (!e.popup) return;
    const HWND hwnd = static_cast<HWND>(e.popup->native_window());
    CHECK(GetWindow(hwnd, GW_OWNER) == e.owner);
    CHECK(GetActiveWindow() == e.owner);
    CHECK(GetFocus() == e.view);
    check_content(*e.popup);
    RECT rect{};
    GetWindowRect(hwnd, &rect);
    const float scale = static_cast<float>(GetDpiForWindow(e.view)) / 96;
    POINT anchor{static_cast<LONG>(40 * scale), static_cast<LONG>(60 * scale)};
    ClientToScreen(e.view, &anchor);
    CHECK(rect.left == anchor.x && rect.top == anchor.y);
    MONITORINFO info{sizeof(info)};
    GetMonitorInfoW(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST), &info);
    CHECK(rect.left >= info.rcWork.left && rect.right <= info.rcWork.right);
    CHECK(rect.top >= info.rcWork.top && rect.bottom <= info.rcWork.bottom);
    e.popup->set_size(220, 140);
    check_content(*e.popup);
    RECT enlarged{};
    GetWindowRect(hwnd, &enlarged);
    CHECK(enlarged.right - enlarged.left == std::lround(220 * e.popup->backing_scale()));
    SetWindowPos(e.owner, nullptr, 160, 160, 700, 500, SWP_NOZORDER | SWP_NOACTIVATE);
    RECT moved{};
    GetWindowRect(hwnd, &moved);
    CHECK(moved.left != enlarged.left && moved.top != enlarged.top);
}
FRAMEWORK_TEST(outside_click_is_consumed_and_child_capture_keeps_child_clicks) {
  with_input([](Editor& e, Input input) {
    e.open();
    if (!e.popup) return;
    int child_clicks = 0;
    HWND child = CreateWindowExW(0, plain_class(), L"Child", WS_CHILD | WS_VISIBLE,
        0, 0, 60, 40, static_cast<HWND>(e.popup->content_view()), nullptr,
        GetModuleHandleW(nullptr), nullptr);
    SetWindowSubclass(child, count_clicks, 1, reinterpret_cast<DWORD_PTR>(&child_clicks));
    SetCapture(child);
    click(input, child);
    CHECK(child_clicks == 1);
    CHECK(e.popup->is_open() && e.reports == 0);
    ReleaseCapture();
    click(input, child);
    CHECK(child_clicks == 2);
    CHECK(e.popup->is_open() && e.reports == 0);
    click(input, e.owner, 4, 4);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::outside_click);
    CHECK(e.clicks == 0);
    CHECK(!e.popup->is_open());
    click(input, e.owner, 4, 4);
    CHECK(e.clicks == 1);
  });
}
FRAMEWORK_TEST(a_quick_second_press_outside_closes_too) {
    Editor e;
    e.open();
    if (!e.popup) return;
    CHECK(PostMessageW(e.owner, WM_LBUTTONDBLCLK, MK_LBUTTON, MAKELPARAM(4, 4)));
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::outside_click);
}
LRESULT CALLBACK track_title(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp, UINT_PTR, DWORD_PTR data) {
    if (msg == WM_NCACTIVATE) *reinterpret_cast<bool*>(data) = wp != FALSE;
    return DefSubclassProc(hwnd, msg, wp, lp);
}
FRAMEWORK_TEST(escape_without_popup_focus_passes_through) {
  with_input([](Editor& e, Input input) {
    e.open(false);
    if (!e.popup) return;
    SetFocus(e.view);
    press(input, VK_ESCAPE);
    CHECK(e.popup->is_open());
    CHECK(e.reports == 0);
  });
}
FRAMEWORK_TEST(escape_uses_the_keyboard_queue) {
  with_input([](Editor& e, Input input) {
    bool title_active = false;
    SetWindowSubclass(e.owner, track_title, 2, reinterpret_cast<DWORD_PTR>(&title_active));
    e.open(true);
    if (!e.popup) return;
    CHECK(GetFocus() == e.popup->native_window());
    CHECK(title_active);
    RemoveWindowSubclass(e.owner, track_title, 2);
    press(input, VK_ESCAPE);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::escape);
  });
}
FRAMEWORK_TEST(content_child_receives_keyboard_input_and_escape) {
  with_input([](Editor& e, Input input) {
    e.open(true);
    if (!e.popup) return;
    HWND edit = CreateWindowExW(0, L"EDIT", L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP,
        0, 0, 100, 30, static_cast<HWND>(e.popup->content_view()), nullptr,
        GetModuleHandleW(nullptr), nullptr);
    CHECK(edit != nullptr);
    SetFocus(edit);
    settle();
    CHECK(e.popup->is_open());
    press(input, 'A');
    CHECK(pump([&] { return GetWindowTextLengthW(edit) == 1; }));
    press(input, VK_ESCAPE);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::escape);
  });
}
FRAMEWORK_TEST(outside_click_closes_even_when_a_content_child_has_capture) {
  with_input([](Editor& e, Input input) {
    e.open();
    if (!e.popup) return;
    HWND child = static_cast<HWND>(e.popup->content_view());
    SetCapture(child);
    click(input, e.owner, 4, 4);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::outside_click);
    CHECK(e.clicks == 0);
    CHECK(GetCapture() == nullptr);
  });
}
thread_local bool dismiss_on_show = false;
LRESULT CALLBACK dismiss_when_shown(int code, WPARAM wp, LPARAM lp) {
    if (code == HC_ACTION && dismiss_on_show) {
        const auto& message = *reinterpret_cast<CWPSTRUCT*>(lp);
        if (message.message == WM_SHOWWINDOW && message.wParam) {
            wchar_t title[16]{};
            GetWindowTextW(message.hwnd, title, 16);
            if (std::wstring(title) == L"Popup") {
                dismiss_on_show = false;
                SendMessageW(message.hwnd, WM_KEYDOWN, VK_ESCAPE, 0);
            }
        }
    }
    return CallNextHookEx(nullptr, code, wp, lp);
}
FRAMEWORK_TEST(dismissal_is_ready_before_the_window_is_shown) {
    Editor e;
    HHOOK hook = SetWindowsHookExW(WH_CALLWNDPROC, dismiss_when_shown, nullptr, GetCurrentThreadId());
    CHECK(hook != nullptr);
    dismiss_on_show = true;
    e.open();
    UnhookWindowsHookEx(hook);
    CHECK(!dismiss_on_show);
    if (!e.popup) return;
    CHECK(!e.popup->is_open());
    CHECK(e.reports == 0);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::escape);
}
FRAMEWORK_TEST(native_destruction_reports_once_after_is_open_clears) {
    Editor e;
    e.open();
    if (!e.popup) return;
    HWND hwnd = static_cast<HWND>(e.popup->native_window());
    DestroyWindow(hwnd);
    CHECK(!e.popup->is_open());
    CHECK(e.popup->content_view() == nullptr);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::client);
    settle();
    CHECK(e.reports == 1);
}
FRAMEWORK_TEST(parent_destroyed_reports_parent_closed) {
    Editor e;
    e.open();
    if (!e.popup) return;
    int deactivated = 0;
    SetWindowSubclass(e.owner, count_deactivations, 2, reinterpret_cast<DWORD_PTR>(&deactivated));
    DestroyWindow(e.owner);
    std::printf("the active owner was deactivated %d time(s) before it was gone\n", deactivated);
    CHECK(pump([&] { return e.reports == 1; }));
    std::printf("reported reason %d, parent_closed is %d\n", e.reason ? static_cast<int>(*e.reason) : -1,
                static_cast<int>(PopupDismissReason::parent_closed));
    CHECK(e.reason == PopupDismissReason::parent_closed);
    CHECK(!e.popup->is_open());
}
// Windows deactivates an active owner before it destroys it, which depends on
// what the desktop has in front; here the message always comes.
FRAMEWORK_TEST(parent_deactivated_by_its_own_destruction_reports_parent_closed) {
    Editor e;
    e.open();
    if (!e.popup) return;
    SendMessageW(e.owner, WM_ACTIVATEAPP, FALSE, 0);
    CHECK(!e.popup->is_open());
    DestroyWindow(e.owner);
    CHECK(pump([&] { return e.reports == 1; }));
    std::printf("reported reason %d, parent_closed is %d\n", e.reason ? static_cast<int>(*e.reason) : -1,
                static_cast<int>(PopupDismissReason::parent_closed));
    CHECK(e.reason == PopupDismissReason::parent_closed);
    settle();
    CHECK(e.reports == 1);
}
FRAMEWORK_TEST(deactivated_application_reports_focus_lost) {
    Editor e;
    e.open();
    if (!e.popup) return;
    SendMessageW(e.owner, WM_ACTIVATEAPP, FALSE, 0);
    CHECK(!e.popup->is_open());
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::focus_lost);
}
FRAMEWORK_TEST(focus_to_another_window_closes_the_popup) {
    Editor e;
    e.open(true);
    if (!e.popup) return;
    HWND other = CreateWindowExW(0, plain_class(), L"Other", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
        800, 80, 300, 300, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    SetActiveWindow(other);
    SetFocus(other);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::focus_lost);
    DestroyWindow(other);
}
FRAMEWORK_TEST(parent_focus_is_reclaimed_a_bounded_number_of_times) {
    Editor e;
    e.open(true);
    if (!e.popup) return;
    for (int i = 0; i < 3; ++i) {
        SetFocus(e.view);
        CHECK(pump([&] { return GetFocus() == e.popup->native_window(); }));
        CHECK(e.popup->is_open());
    }
    SetFocus(e.view);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::focus_lost);
}
FRAMEWORK_TEST(dismissal_is_posted_and_may_close_or_destroy_the_popup) {
    Editor e;
    for (bool destroy : {false, true}) {
        int reports = 0;
        PopupWindowOptions options;
        options.view = e.view;
        options.width = 100; options.height = 60; options.takes_key_focus = false;
        e.popup = PopupWindow::open(e.scope, options, [&](auto why) {
            CHECK(why == PopupDismissReason::escape);
            ++reports;
            if (destroy) e.popup.reset(); else e.popup->close();
        });
        CHECK(e.popup != nullptr);
        if (!e.popup) return;
        SendMessageW(static_cast<HWND>(e.popup->native_window()), WM_KEYDOWN, VK_ESCAPE, 0);
        CHECK(reports == 0);
        CHECK(pump([&] { return reports == 1; }));
        settle();
        CHECK(reports == 1);
    }
}
FRAMEWORK_TEST(scope_destruction_closes_without_a_callback) {
    Editor e;
    auto scope = std::make_unique<MainThreadScope>();
    PopupWindowOptions options;
    options.view = e.view; options.width = 100; options.height = 60;
    e.popup = PopupWindow::open(*scope, options, [&](auto) { ++e.reports; });
    CHECK(e.popup != nullptr);
    if (!e.popup) return;
    const HWND hwnd = static_cast<HWND>(e.popup->native_window());
    scope.reset();
    CHECK(!IsWindow(hwnd));
    CHECK(!e.popup->is_open());
    settle();
    CHECK(e.reports == 0);
}
FRAMEWORK_TEST(placement_uses_each_available_monitor_work_area) {
    std::vector<RECT> monitors;
    EnumDisplayMonitors(nullptr, nullptr, [](HMONITOR monitor, HDC, LPRECT, LPARAM data) -> BOOL {
        MONITORINFO info{sizeof(info)};
        if (GetMonitorInfoW(monitor, &info))
            reinterpret_cast<std::vector<RECT>*>(data)->push_back(info.rcWork);
        return TRUE;
    }, reinterpret_cast<LPARAM>(&monitors));
    CHECK(!monitors.empty());
    for (const auto& work : monitors) {
        Editor e;
        SetWindowPos(e.owner, nullptr, work.left + 40, work.top + 40, 640, 480,
                     SWP_NOZORDER | SWP_NOACTIVATE);
        e.open();
        if (!e.popup) return;
        RECT rect{};
        GetWindowRect(static_cast<HWND>(e.popup->native_window()), &rect);
        CHECK(rect.left >= work.left && rect.right <= work.right);
        CHECK(rect.top >= work.top && rect.bottom <= work.bottom);
        check_content(*e.popup);
        std::printf("monitor (%ld,%ld), scale %.2f\n", work.left, work.top, e.popup->backing_scale());
    }
    if (monitors.size() < 2)
        std::printf("Mixed-DPI hardware coverage unavailable: one monitor.\n");
}
FRAMEWORK_TEST(two_live_popups_have_independent_window_classes) {
  with_input([](Editor& e, Input input) {
    e.open();
    if (!e.popup) return;
    PopupWindowOptions options;
    options.view = e.view; options.width = 100; options.height = 60;
    options.takes_key_focus = false;
    auto second = PopupWindow::open(e.scope, options, [](auto) {});
    CHECK(second != nullptr);
    if (!second) return;
    wchar_t first_name[96]{}, second_name[96]{};
    GetClassNameW(static_cast<HWND>(e.popup->native_window()), first_name, 96);
    GetClassNameW(static_cast<HWND>(second->native_window()), second_name, 96);
    CHECK(std::wstring(first_name) != second_name);
    second.reset();
    CHECK(e.popup->is_open());
    click(input, e.owner, 4, 4);
    CHECK(pump([&] { return e.reports == 1; }));
    CHECK(e.reason == PopupDismissReason::outside_click);
  });
}
FRAMEWORK_TEST(window_classes_are_released_after_the_last_close) {
    Editor e;
    for (int i = 0; i < 3; ++i) {
        e.open();
        if (!e.popup) return;
        wchar_t name[96]{};
        HWND hwnd = static_cast<HWND>(e.popup->native_window());
        GetClassNameW(hwnd, name, 96);
        auto module = reinterpret_cast<HINSTANCE>(GetWindowLongPtrW(hwnd, GWLP_HINSTANCE));
        WNDCLASSEXW cls{sizeof(cls)};
        CHECK(GetClassInfoExW(module, name, &cls));
        e.popup.reset();
        CHECK(!GetClassInfoExW(module, name, &cls));
    }
}
} // namespace
int main() {
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    return framework_test::run_all();
}
