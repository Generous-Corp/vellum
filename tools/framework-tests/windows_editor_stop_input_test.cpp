// PluginViewHost::stop_input() on the Windows editor host.

// timing-stress-exempt: the waits only let frames and a 20 ms long press happen; a longer one changes nothing.

#include <vellum/platform/win32_sane.hpp>

#include "stopped_input_scenes.hpp"

#include <vellum/view/text_editor.hpp>
#include <vellum/view/widgets.hpp>

#include <UIAutomation.h>
#include <wrl/client.h>

#include <memory>
#include <thread>

namespace {

using namespace vellum::view;
using namespace framework_test;
using Microsoft::WRL::ComPtr;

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

// Runs `steps` as a screen reader would, on a thread of its own, while this
// thread keeps answering for the editor.
void as_screen_reader(HWND editor, const std::function<void(IUIAutomation&, IUIAutomationElement&)>& steps) {
    std::atomic<bool> done{false};
    std::thread client([&] {
        CHECK(SUCCEEDED(CoInitializeEx(nullptr, COINIT_MULTITHREADED)));
        {
            ComPtr<IUIAutomation> automation;
            ComPtr<IUIAutomationElement> window;
            CHECK(SUCCEEDED(CoCreateInstance(__uuidof(CUIAutomation), nullptr, CLSCTX_INPROC_SERVER,
                                             IID_PPV_ARGS(automation.GetAddressOf()))));
            if (automation) {
                CHECK(SUCCEEDED(automation->ElementFromHandle(editor, window.GetAddressOf())));
            }
            CHECK(window != nullptr);
            if (window) steps(*automation.Get(), *window.Get());
        }
        CoUninitialize();
        done = true;
    });
    while (!done) {
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 10, QS_ALLINPUT);
        pump();
    }
    client.join();
}

ComPtr<IUIAutomationElement> element_named(IUIAutomation& automation, IUIAutomationElement& window,
                                           const wchar_t* name) {
    VARIANT key{};
    key.vt = VT_BSTR;
    key.bstrVal = SysAllocString(name);
    ComPtr<IUIAutomationCondition> condition;
    CHECK(SUCCEEDED(automation.CreatePropertyCondition(UIA_NamePropertyId, key,
                                                       condition.GetAddressOf())));
    VariantClear(&key);
    ComPtr<IUIAutomationElement> element;
    if (condition) {
        CHECK(SUCCEEDED(window.FindFirst(TreeScope_Descendants, condition.Get(),
                                         element.GetAddressOf())));
    }
    CHECK(element != nullptr);
    return element;
}

template <typename Pattern>
ComPtr<Pattern> pattern_of(IUIAutomationElement& element, PATTERNID id) {
    ComPtr<IUnknown> unknown;
    ComPtr<Pattern> pattern;
    CHECK(SUCCEEDED(element.GetCurrentPattern(id, unknown.GetAddressOf())));
    if (unknown) CHECK(SUCCEEDED(unknown.As(&pattern)));
    CHECK(pattern != nullptr);
    return pattern;
}

FRAMEWORK_TEST(a_screen_reader_can_no_longer_change_anything) {
    const HRESULT com = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    CHECK(SUCCEEDED(com));
    int changes = 0;
    View root;
    root.set_bounds({0, 0, 120, 80});
    auto fader = std::make_unique<Fader>();
    fader->set_access_label("Fader");
    fader->set_bounds({0, 0, 20, 80});
    fader->on_change = [&](float) { ++changes; };
    root.add_child(std::move(fader));
    auto text = std::make_unique<TextEditor>();
    text->set_access_label("Text");
    text->set_bounds({30, 0, 40, 20});
    text->on_change = [&](const std::string&) { ++changes; };
    root.add_child(std::move(text));
    const auto add_button = [&](const char* label, float y) {
        auto button = std::make_unique<View>();
        button->set_focusable(true);
        button->set_access_role(View::AccessRole::button);
        button->set_access_label(label);
        button->set_bounds({80, y, 20, 20});
        View* added = button.get();
        root.add_child(std::move(button));
        return added;
    };
    const View* first_view = add_button("First", 0);
    const View* second_view = add_button("Second", 40);

    open_editor(root, [&](InputDriver& driver) {
        const auto editor = static_cast<HWND>(driver.host->native_handle());
        as_screen_reader(editor, [&](IUIAutomation& automation, IUIAutomationElement& window) {
            auto fader = element_named(automation, window, L"Fader");
            auto text = element_named(automation, window, L"Text");
            auto first = element_named(automation, window, L"First");
            auto second = element_named(automation, window, L"Second");
            if (!fader || !text || !first || !second) return;
            // Held from before the call, as a real client would.
            auto range = pattern_of<IUIAutomationRangeValuePattern>(*fader.Get(),
                                                                   UIA_RangeValuePatternId);
            auto value = pattern_of<IUIAutomationValuePattern>(*text.Get(), UIA_ValuePatternId);
            if (!range || !value) return;
            const auto set_text = [&](const wchar_t* to) {
                BSTR string = SysAllocString(to);
                const HRESULT result = value->SetValue(string);
                SysFreeString(string);
                return result;
            };
            CHECK(SUCCEEDED(range->SetValue(0.25)));
            CHECK(changes == 1);
            CHECK(SUCCEEDED(set_text(L"before")));
            CHECK(changes == 2);
            first->SetFocus();
            CHECK(first_view->has_focus());

            // From this thread: the call may come from any.
            CHECK(driver.host->stop_input());
            // What a client gets back for a refusal is up to Windows.
            range->SetValue(0.75);
            set_text(L"after");
            second->SetFocus();
            CHECK(!second_view->has_focus());
            CHECK(changes == 2);
            // It can still read, and is told that nothing can be changed.
            double position = 0;
            CHECK(SUCCEEDED(range->get_CurrentValue(&position)));
            CHECK(position > 0.24 && position < 0.26);
            BOOL flag = TRUE;
            CHECK(SUCCEEDED(fader->get_CurrentIsEnabled(&flag)));
            CHECK(!flag);
            CHECK(SUCCEEDED(range->get_CurrentIsReadOnly(&flag)));
            CHECK(flag);
        });
    });
    if (SUCCEEDED(com)) CoUninitialize();
}

}  // namespace

int main() {
    return run_all();
}
