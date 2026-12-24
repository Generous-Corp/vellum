// PluginViewHost::stop_input() on the Windows editor host.

// timing-stress-exempt: the waits only let frames and a 20 ms long press happen; a longer one changes nothing.

#include <vellum/platform/win32_sane.hpp>

#include "stopped_input_scenes.hpp"

namespace {

using namespace vellum::view;
using namespace framework_test;

int g_parent_presses = 0;

LRESULT CALLBACK parent_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message >= WM_KEYFIRST && message <= WM_KEYLAST) {
        g_parent_presses += message == WM_KEYDOWN;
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

void run_frames() {
    for (int i = 0; i < 6; ++i) {
        Sleep(15);
        pump();
    }
}

void open_editor(View& root, const std::function<void(InputDriver&)>& steps) {
    static const ATOM atom = [] {
        WNDCLASSW wc{};
        wc.lpfnWndProc = parent_proc;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.lpszClassName = L"VellumStopInputTestParent";
        return RegisterClassW(&wc);
    }();
    (void)atom;
    HWND parent = CreateWindowExW(0, L"VellumStopInputTestParent", L"editor parent",
                                  WS_OVERLAPPEDWINDOW | WS_VISIBLE, 40, 40, 400, 300, nullptr,
                                  nullptr, GetModuleHandleW(nullptr), nullptr);
    PluginViewHost::Options options;
    options.size = {120, 80};
    auto host = PluginViewHost::create(root, options);
    host->attach_to_parent(parent);
    pump();
    const auto window = [&] { return static_cast<HWND>(host->native_handle()); };
    const auto send = [&](UINT message, WPARAM wparam, float x, float y) {
        SendMessageW(window(), message, wparam,
                     MAKELPARAM(static_cast<short>(x), static_cast<short>(y)));
    };
    InputDriver driver;
    driver.host = host.get();
    driver.move = [&](float x, float y) { send(WM_MOUSEMOVE, 0, x, y); };
    driver.press = [&](float x, float y) { send(WM_LBUTTONDOWN, MK_LBUTTON, x, y); };
    driver.drag = [&](float x, float y) { send(WM_MOUSEMOVE, MK_LBUTTON, x, y); };
    driver.release = [&](float x, float y) { send(WM_LBUTTONUP, 0, x, y); };
    driver.wheel = [&] {
        POINT at{60, 40};
        ClientToScreen(window(), &at);
        SendMessageW(window(), WM_MOUSEWHEEL, MAKEWPARAM(0, WHEEL_DELTA), MAKELPARAM(at.x, at.y));
    };
    driver.key = [&] {
        const LPARAM scan = static_cast<LPARAM>(MapVirtualKeyW('A', MAPVK_VK_TO_VSC)) << 16;
        PostMessageW(GetFocus(), WM_KEYDOWN, 'A', 1 | scan);
        pump();
        PostMessageW(GetFocus(), WM_KEYUP, 'A', 1 | scan | LPARAM{0xC0000000});
        pump();
    };
    driver.keys_handed_on = [] { return g_parent_presses; };
    driver.frames = run_frames;
    driver.close = [&] { host.reset(); };
    steps(driver);
    host.reset();
    DestroyWindow(parent);
    pump();
}

FRAMEWORK_TEST(no_view_in_an_editor_hears_input_after_it_was_stopped) {
    check_stopped_input(open_editor);
}

// The key belongs to the host application even before a frame has given the
// keyboard back to it.
FRAMEWORK_TEST(a_key_goes_to_the_host_application_at_once) {
    int calls = 0;
    InputListener root(calls, InputScene::text_focus);
    root.set_bounds({0, 0, 120, 80});
    open_editor(root, [&](InputDriver& driver) {
        driver.press(60, 40);
        driver.release(60, 40);
        const int handed_on = driver.keys_handed_on();
        driver.key();
        CHECK(driver.keys_handed_on() == handed_on);
        HWND editor = GetFocus();
        CHECK(editor == static_cast<HWND>(driver.host->native_handle()));
        const int before = calls;
        CHECK(driver.host->stop_input());
        // Or a parent that is a dialog would leave Tab and Enter to the editor.
        CHECK(SendMessageW(editor, WM_GETDLGCODE, 0, 0) == 0);
        driver.key();
        CHECK(driver.keys_handed_on() == handed_on + 1);
        CHECK(calls == before);
    });
}

}  // namespace

int main() {
    return run_all();
}
