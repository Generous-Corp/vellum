#include "windows_test_window.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/accessibility.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/sdl_window_host.hpp>
#include <vellum/view/text_accessibility.hpp>
#include <vellum/view/view.hpp>

#include "../../framework/core/view/platform/win/accessibility_win_internal.hpp"
#include "../../framework/core/view/platform/win/accessibility_win_providers.hpp"

#include <UIAutomation.h>
#include <wrl/client.h>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <functional>
#include <iterator>
#include <memory>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <utility>

using namespace vellum::view;

namespace {

// The framework refuses to publish UIA providers from a non-STA window thread
// and never initializes COM on the host's thread, so the test's main thread
// (the window thread here) owns its STA, like a real host application.
const HRESULT test_main_thread_sta = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);

class UiaDisconnectProbe {
public:
    UiaDisconnectProbe() {
        active_ = this;
        set_uia_disconnect_observer_for_testing(record_disconnect);
    }

    ~UiaDisconnectProbe() {
        set_uia_disconnect_observer_for_testing(nullptr);
        active_ = nullptr;
        if (provider_) provider_->Release();
        if (SUCCEEDED(com_result)) CoUninitialize();
    }

    void check_provider_is_retired() const {
        CHECK(disconnects == 1);
        CHECK(provider_ != nullptr);
        if (!provider_) return;
        VARIANT value{};
        CHECK(provider_->GetPropertyValue(UIA_NamePropertyId, &value) ==
              UIA_E_ELEMENTNOTAVAILABLE);
        VariantClear(&value);
    }

    HRESULT com_result = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    int disconnects = 0;

private:
    static void record_disconnect(IRawElementProviderSimple* provider) {
        ++active_->disconnects;
        if (!active_->provider_) {
            provider->AddRef();
            active_->provider_ = provider;
        }
    }

    static inline UiaDisconnectProbe* active_ = nullptr;
    IRawElementProviderSimple* provider_ = nullptr;
};

void check_window_publishes_provider(HWND hwnd) {
    CHECK(SendMessageW(hwnd, WM_GETOBJECT, 0, UiaRootObjectId) != 0);
    constexpr LPARAM unknown_object_id = 42;
    CHECK(SendMessageW(hwnd, WM_GETOBJECT, 0, unknown_object_id) ==
          DefWindowProcW(hwnd, WM_GETOBJECT, 0, unknown_object_id));
}

} // namespace

FRAMEWORK_TEST(windows_editor_host_publishes_and_disconnects_uia) {
    for (bool destroy_hwnd_first : {false, true}) {
        UiaDisconnectProbe probe;
        CHECK(SUCCEEDED(probe.com_result));
        if (FAILED(probe.com_result)) return;
        {
            View root;
            root.set_access_label("Plug-in editor");
            PluginViewHost::Options options;
            options.size = {64, 64};
            auto host = PluginViewHost::create(root, options);
            CHECK(host != nullptr);
            if (!host) return;
            const auto hwnd = static_cast<HWND>(host->native_handle());
            CHECK(hwnd != nullptr);
            if (!hwnd) return;
            check_window_publishes_provider(hwnd);
            CHECK(probe.disconnects == 0);
            if (destroy_hwnd_first) {
                CHECK(DestroyWindow(hwnd));
                CHECK(host->native_handle() == nullptr);
                CHECK(probe.disconnects == 1);
            }
            host.reset();
            CHECK(!IsWindow(hwnd));
        }
        probe.check_provider_is_retired();
    }
}

FRAMEWORK_TEST(windows_sdl_host_publishes_and_disconnects_uia) {
    UiaDisconnectProbe probe;
    CHECK(SUCCEEDED(probe.com_result));
    if (FAILED(probe.com_result)) return;
    {
        View root;
        root.set_access_label("Standalone editor");
        SdlWindowHost::Options options;
        options.width = 64;
        options.height = 64;
        auto host = SdlWindowHost::create(root, options);
        CHECK(host != nullptr);
        if (!host) return;
        const auto hwnd = static_cast<HWND>(host->native_content_view_handle());
        CHECK(hwnd != nullptr);
        if (!hwnd) return;
        check_window_publishes_provider(hwnd);
        CHECK(probe.disconnects == 0);
        host.reset();
        CHECK(!IsWindow(hwnd));
    }
    probe.check_provider_is_retired();
}

FRAMEWORK_TEST(windows_provider_is_not_published_from_an_mta_thread) {
    // ProviderOptions_UseComThreading only serializes callbacks onto the window
    // thread for an STA owner; an MTA owner must not publish providers.
    bool published = true;
    std::thread mta([&] {
        const auto com = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        CHECK(SUCCEEDED(com));
        if (FAILED(com)) return;
        View root;
        AccessibilityRegistration provider(init_accessibility(root, nullptr));
        published = provider.get() != nullptr;
        provider.release();
        CoUninitialize();
    });
    mta.join();
    CHECK(!published);
}

FRAMEWORK_TEST(windows_provider_accepts_notifications_and_retires_the_tree) {
    View root;
    auto child = std::make_unique<View>();
    child->set_access_role(View::AccessRole::button);
    child->set_access_label("Accessible child");
    root.add_child(std::move(child));
    AccessibilityRegistration provider(init_accessibility(root, nullptr));
    CHECK(provider.get() != nullptr);
    if (!provider.get()) return;

    notify_accessibility_value_changed(provider.get(), *root.child_at(0));
    notify_accessibility_focus_changed(provider.get(), *root.child_at(0));
    notify_accessibility_name_changed(provider.get(), *root.child_at(0));
    accessibility_tree_will_change(root);
    accessibility_pump(provider.get());
    CHECK(accessibility_tree_retirement_ready(root));
    accessibility_tree_changed(root);

    provider.release();
    CHECK(provider.get() == nullptr);
    CHECK(accessibility_tree_retirement_ready(root));
}

namespace {

using Microsoft::WRL::ComPtr;
constexpr UINT run_on_window_thread = WM_APP + 1;
constexpr UINT client_finished = WM_APP + 2;
constexpr wchar_t window_class[] = L"VellumUiaClientTest";
using WindowAction = std::function<void()>;

LRESULT CALLBACK test_window_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message == run_on_window_thread) {
        (*reinterpret_cast<const WindowAction*>(lparam))();
        return 0;
    }
    return DefWindowProcW(hwnd, message, wparam, lparam);
}

void on_window_thread(HWND hwnd, const WindowAction& action) {
    SendMessageW(hwnd, run_on_window_thread, 0, reinterpret_cast<LPARAM>(&action));
}

template <typename Test>
void with_uia_client(View& root, Test test, UiaTransformSource transform = {}) {
    UiaDisconnectProbe probe;
    CHECK(SUCCEEDED(probe.com_result));
    if (FAILED(probe.com_result)) return;
    const auto instance = GetModuleHandleW(nullptr);
    WNDCLASSW window{};
    window.lpfnWndProc = test_window_proc;
    window.hInstance = instance;
    window.lpszClassName = window_class;
    if (!RegisterClassW(&window) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
        CHECK(false);
        return;
    }
    const auto hwnd = CreateWindowExW(WS_EX_TOPMOST | WS_EX_NOACTIVATE, window_class, L"UIA test",
                                     WS_POPUP, 80, 80, 400, 300,
                                     nullptr, nullptr, instance, nullptr);
    CHECK(hwnd != nullptr);
    if (!hwnd) return;
    if (!framework_test::may_use_the_screen()) framework_test::make_transparent(hwnd);
    ShowWindow(hwnd, SW_SHOWNOACTIVATE);
    AccessibilityRegistration registration;
    install_uia_window_subclass(root, hwnd, registration, std::move(transform));
    CHECK(registration.get() != nullptr);
    if (!registration.get()) {
        DestroyWindow(hwnd);
        return;
    }

    // UIA clients use a separate MTA. The HWND STA continues processing
    // window messages and COM calls while the client queries its providers.
    MSG message{};
    PeekMessageW(&message, nullptr, 0, 0, PM_NOREMOVE);
    const auto owner = GetCurrentThreadId();
    std::thread client([&] {
        const auto com = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        CHECK(SUCCEEDED(com));
        if (SUCCEEDED(com)) {
            try {
                ComPtr<IUIAutomation> automation;
                const auto result = CoCreateInstance(__uuidof(CUIAutomation), nullptr, CLSCTX_INPROC_SERVER,
                                                     IID_PPV_ARGS(automation.GetAddressOf()));
                CHECK(SUCCEEDED(result));
                if (automation) test(*automation.Get(), hwnd, registration.get());
            } catch (...) {
                CHECK(false);
            }
            CoUninitialize();
        }
        PostThreadMessageW(owner, client_finished, 0, 0);
    });
    while (GetMessageW(&message, nullptr, 0, 0) > 0 && message.message != client_finished) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    client.join();
    DestroyWindow(hwnd);
}

ComPtr<IUIAutomationElement> window_element(IUIAutomation& client, HWND hwnd) {
    ComPtr<IUIAutomationElement> root;
    CHECK(SUCCEEDED(client.ElementFromHandle(hwnd, root.GetAddressOf())));
    CHECK(root != nullptr);
    return root;
}

ComPtr<IUIAutomationElement> find_element(IUIAutomation& client, IUIAutomationElement& parent,
                                         PROPERTYID property, const wchar_t* value) {
    VARIANT key{};
    key.vt = VT_BSTR;
    key.bstrVal = SysAllocString(value);
    ComPtr<IUIAutomationCondition> condition;
    CHECK(SUCCEEDED(client.CreatePropertyCondition(property, key, condition.GetAddressOf())));
    VariantClear(&key);
    ComPtr<IUIAutomationElement> element;
    if (condition)
        CHECK(SUCCEEDED(parent.FindFirst(TreeScope_Children, condition.Get(), element.GetAddressOf())));
    return element;
}

bool is_string(BSTR value, std::wstring_view expected) {
    return value && std::wstring_view(value, SysStringLen(value)) == expected;
}

bool check_name(IUIAutomationElement& element, std::wstring_view expected) {
    BSTR name = nullptr;
    CHECK(SUCCEEDED(element.get_CurrentName(&name)));
    const bool right = is_string(name, expected);
    CHECK(right);
    if (!right) std::printf("  the name is \"%ls\"\n", name ? name : L"");
    SysFreeString(name);
    return right;
}

class TestMeter : public View, public AccessibilityValueInterface {
public:
    double get_current_value() const override { return value_; }
    void set_current_value(double value) override { value_ = value; }
    double get_minimum_value() const override { return 0.0; }
    double get_maximum_value() const override { return 1.0; }

private:
    double value_ = 0.0;
};

class TestTextField : public View, public AccessibilityTextInterface {
public:
    std::string get_text() const override { return text_; }
    void set_text(std::string_view text) override { text_ = std::string(text); }
    bool is_editable() const override { return true; }

private:
    std::string text_;
};

class UiaEvents final : public IUIAutomationPropertyChangedEventHandler,
                        public IUIAutomationStructureChangedEventHandler {
public:
    enum Event : unsigned {
        range_value = 1, string_value = 2, name = 4, tree_invalidated = 8, unexpected = 16,
    };

    IFACEMETHODIMP QueryInterface(REFIID iid, void** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid == __uuidof(IUnknown) || iid == __uuidof(IUIAutomationPropertyChangedEventHandler))
            *out = static_cast<IUIAutomationPropertyChangedEventHandler*>(this);
        else if (iid == __uuidof(IUIAutomationStructureChangedEventHandler))
            *out = static_cast<IUIAutomationStructureChangedEventHandler*>(this);
        else
            return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override { return ++refs_; }
    IFACEMETHODIMP_(ULONG) Release() override {
        const ULONG remaining = --refs_;
        if (!remaining) delete this;
        return remaining;
    }

    IFACEMETHODIMP HandlePropertyChangedEvent(IUIAutomationElement*, PROPERTYID property,
                                             VARIANT value) override {
        Event event = unexpected;
        if (property == UIA_RangeValueValuePropertyId && value.vt == VT_R8 && value.dblVal == 0.75)
            event = range_value;
        else if (property == UIA_ValueValuePropertyId && value.vt == VT_BSTR &&
                 is_string(value.bstrVal, L"updated choice"))
            event = string_value;
        else if (property == UIA_NamePropertyId && value.vt == VT_BSTR &&
                 is_string(value.bstrVal, L"Updated meter"))
            event = name;
        record(event);
        return S_OK;
    }

    IFACEMETHODIMP HandleStructureChangedEvent(IUIAutomationElement*, StructureChangeType type,
                                              SAFEARRAY*) override {
        record(type == StructureChangeType_ChildrenInvalidated ? tree_invalidated : unexpected);
        return S_OK;
    }

    unsigned wait_for(unsigned expected) {
        std::unique_lock lock(mutex_);
        changed_.wait_for(lock, std::chrono::seconds(5), [&] {
            return (seen_ & expected) == expected || (seen_ & unexpected);
        });
        return seen_;
    }

private:
    void record(Event event) {
        std::lock_guard lock(mutex_);
        seen_ |= event;
        changed_.notify_one();
    }

    std::atomic<ULONG> refs_{1};
    std::mutex mutex_;
    std::condition_variable changed_;
    unsigned seen_ = 0;
};

// What the editor finds at a point of the screen: "Target", "another" control
// or "nothing". Asked of the editor itself, whatever window is in front.
std::string control_at(void* handle, HWND hwnd, POINT point) {
    std::string found = "nothing";
    on_window_thread(hwnd, [&] {
        ComPtr<IRawElementProviderFragment> fragment;
        CHECK(SUCCEEDED(static_cast<UiaSession*>(handle)->host_provider.load()
                            ->ElementProviderFromPoint(point.x, point.y, fragment.GetAddressOf())));
        ComPtr<IRawElementProviderSimple> control;
        if (!fragment || FAILED(fragment.As(&control))) return;
        VARIANT name{};
        CHECK(SUCCEEDED(control->GetPropertyValue(UIA_NamePropertyId, &name)));
        found = name.vt == VT_BSTR && is_string(name.bstrVal, L"Target") ? "Target" : "another";
        VariantClear(&name);
    });
    return found;
}

void print_window(const char* what, HWND window) {
    wchar_t kind[128] = {}, title[128] = {}, program[MAX_PATH] = {};
    GetClassNameW(window, kind, 128);
    GetWindowTextW(window, title, 128);
    DWORD process = 0, length = MAX_PATH;
    GetWindowThreadProcessId(window, &process);
    if (const HANDLE owner = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, process)) {
        QueryFullProcessImageNameW(owner, 0, program, &length);
        CloseHandle(owner);
    }
    std::printf("  %s: window %p \"%ls\", class %ls, process %lu %ls\n", what,
                static_cast<void*>(window), title, kind, process, program);
}

// The window at the point, and those above `hwnd` that could hide it there.
void print_windows_in_front(HWND hwnd, POINT point) {
    print_window("at the point", WindowFromPoint(point));
    for (HWND above = GetWindow(hwnd, GW_HWNDPREV); above; above = GetWindow(above, GW_HWNDPREV)) {
        RECT area{};
        if (IsWindowVisible(above) && GetWindowRect(above, &area) && PtInRect(&area, point))
            print_window("above the test's window", above);
    }
}

void check_bounds_and_hit_testing(bool behind_another_window) {
    View root;
    root.set_bounds({0, 0, 100, 100});
    auto child = std::make_unique<View>();
    child->set_bounds({20, 30, 12, 8});
    child->set_access_label("Target");
    child->set_access_role(View::AccessRole::button);
    root.add_child(std::move(child));

    double dpi = 1.0;
    with_uia_client(root, [&](IUIAutomation& client, HWND hwnd, void* handle) {
        auto window = window_element(client, hwnd);
        if (!window) return;
        auto target = find_element(client, *window.Get(), UIA_NamePropertyId, L"Target");
        CHECK(target != nullptr);
        if (!target) return;
        POINT origin{};
        CHECK(ClientToScreen(hwnd, &origin));
        HWND cover = nullptr;
        if (behind_another_window) {
            on_window_thread(hwnd, [&] {
                cover = CreateWindowExW(WS_EX_TOPMOST | WS_EX_NOACTIVATE, window_class, L"in front",
                                        WS_POPUP | WS_VISIBLE, origin.x, origin.y, 400, 300,
                                        nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
            });
            CHECK(cover != nullptr);
        }
        for (const double scale : {1.0, 1.5, 2.0}) {
            on_window_thread(hwnd, [&] { dpi = scale; });
            RECT bounds{};
            CHECK(SUCCEEDED(target->get_CurrentBoundingRectangle(&bounds)));
            CHECK(bounds.left == origin.x + 50 * scale);
            CHECK(bounds.top == origin.y + 50 * scale);
            CHECK(bounds.right - bounds.left == 12 * scale);
            CHECK(bounds.bottom - bounds.top == 8 * scale);
            // Clicks go through a window that the user must not see.
            if (!framework_test::may_use_the_screen()) {
                std::printf("  not checked: the element under a point needs the screen\n");
                continue;
            }
            const POINT hit{origin.x + static_cast<LONG>(56 * scale),
                            origin.y + static_cast<LONG>(54 * scale)};
            CHECK(control_at(handle, hwnd, hit) == "Target");
            const LONG left = static_cast<LONG>(bounds.left), top = static_cast<LONG>(bounds.top);
            CHECK(control_at(handle, hwnd, {left, top}) == "Target");
            CHECK(control_at(handle, hwnd, {left - 1, top}) != "Target");
            CHECK(control_at(handle, hwnd, {left, top - 1}) != "Target");
            CHECK(control_at(handle, hwnd, {bounds.right, top}) != "Target");
            CHECK(control_at(handle, hwnd, {left, bounds.bottom}) != "Target");

            // Windows asks the window in front, which can be one of the system:
            // a runner may still show its setup screen.
            const HWND front = WindowFromPoint(hit);
            CHECK(!behind_another_window || front != hwnd);
            if (front != hwnd) {
                std::printf("  not checked: the element under a point, another window is there\n");
                print_windows_in_front(hwnd, hit);
                continue;
            }
            ComPtr<IUIAutomationElement> from_point;
            CHECK(SUCCEEDED(client.ElementFromPoint(hit, from_point.GetAddressOf())));
            CHECK(from_point != nullptr);
            if (from_point && !check_name(*from_point.Get(), L"Target"))
                print_windows_in_front(hwnd, hit);
        }
        if (cover) on_window_thread(hwnd, [&] { DestroyWindow(cover); });
    }, [&] { return UiaClientTransform{dpi, dpi, 30 * dpi, 20 * dpi}; });
}

} // namespace

FRAMEWORK_TEST(windows_uia_bounds_and_hit_testing_use_the_live_viewport) {
    check_bounds_and_hit_testing(false);
}

FRAMEWORK_TEST(windows_uia_hit_testing_works_behind_another_window) {
    check_bounds_and_hit_testing(true);
}

FRAMEWORK_TEST(windows_text_registration_replaces_and_unregisters_the_node) {
    View root;
    auto child = std::make_unique<View>();
    child->set_access_role(View::AccessRole::button);
    child->set_access_label("View sibling");
    root.add_child(std::move(child));
    with_uia_client(root, [&](IUIAutomation& client, HWND hwnd, void*) {
        CHECK(accessibility_backend_name() == "windows-uia");
        auto window = window_element(client, hwnd);
        if (!window) return;
        const auto find_text = [&] {
            return find_element(client, *window.Get(), UIA_AutomationIdPropertyId,
                                L"windows-accessibility-test");
        };
        CHECK(!find_text());
        TextAccessibilityNode node;
        node.id = "windows-accessibility-test";
        node.text = "Initial text";
        register_text_accessibility_node(node);
        CHECK(!find_text());
        node.host_handle = hwnd;
        register_text_accessibility_node(node);
        auto text = find_text();
        CHECK(text != nullptr);
        if (text) check_name(*text.Get(), L"Initial text");

        node.role = TextAccessibilityRole::Button;
        node.text = "Updated text";
        register_text_accessibility_node(node);
        auto updated = find_text();
        CHECK(updated != nullptr);
        if (updated) {
            check_name(*updated.Get(), L"Updated text");
            CONTROLTYPEID type{};
            CHECK(SUCCEEDED(updated->get_CurrentControlType(&type)));
            CHECK(type == UIA_ButtonControlTypeId);
            ComPtr<IUIAutomationTreeWalker> walker;
            CHECK(SUCCEEDED(client.get_RawViewWalker(walker.GetAddressOf())));
            if (walker) {
                ComPtr<IUIAutomationElement> previous;
                CHECK(SUCCEEDED(walker->GetPreviousSiblingElement(updated.Get(), previous.GetAddressOf())));
                CHECK(previous != nullptr);
                if (previous) check_name(*previous.Get(), L"View sibling");
            }
        }
        unregister_text_accessibility_node(node.id);
        CHECK(!find_text());
        CHECK(snapshot_accessibility_nodes().empty());
    });
}

FRAMEWORK_TEST(windows_uia_notifications_report_pattern_properties_and_current_name) {
    View root;
    auto meter = std::make_unique<TestMeter>();
    auto* meter_view = meter.get();
    meter->set_access_role(View::AccessRole::meter);
    meter->set_access_label("Meter");
    root.add_child(std::move(meter));
    auto combo = std::make_unique<View>();
    auto* combo_view = combo.get();
    combo->set_access_role(View::AccessRole::combo_box);
    combo->set_access_value("choice");
    root.add_child(std::move(combo));

    with_uia_client(root, [&](IUIAutomation& client, HWND hwnd, void* provider) {
        auto window = window_element(client, hwnd);
        if (!window) return;
        ComPtr<UiaEvents> events;
        events.Attach(new UiaEvents);
        PROPERTYID properties[] = {
            UIA_RangeValueValuePropertyId, UIA_ValueValuePropertyId,
            UIA_NamePropertyId, UIA_ToggleToggleStatePropertyId,
        };
        const auto subscribed = client.AddPropertyChangedEventHandlerNativeArray(
            window.Get(), TreeScope_Descendants, nullptr, events.Get(), properties,
            static_cast<int>(std::size(properties)));
        CHECK(SUCCEEDED(subscribed));
        if (FAILED(subscribed)) return;

        on_window_thread(hwnd, [&] {
            meter_view->set_current_value(0.75);
            notify_accessibility_value_changed(provider, *meter_view);
            combo_view->set_access_value("updated choice");
            notify_accessibility_value_changed(provider, *combo_view);
            meter_view->set_access_label("Updated meter");
            notify_accessibility_name_changed(provider, *meter_view);
        });
        constexpr unsigned expected = UiaEvents::range_value | UiaEvents::string_value | UiaEvents::name;
        CHECK(events->wait_for(expected) == expected);
        CHECK(SUCCEEDED(client.RemovePropertyChangedEventHandler(window.Get(), events.Get())));
    });
}

template <typename Pattern>
ComPtr<Pattern> current_pattern(IUIAutomationElement& element, PATTERNID id) {
    ComPtr<IUnknown> unknown;
    CHECK(SUCCEEDED(element.GetCurrentPattern(id, unknown.GetAddressOf())));
    CHECK(unknown != nullptr);
    ComPtr<Pattern> pattern;
    if (unknown) CHECK(SUCCEEDED(unknown.As(&pattern)));
    return pattern;
}

bool pattern_available(IUIAutomationElement& element, PROPERTYID property) {
    VARIANT available{};
    CHECK(SUCCEEDED(element.GetCurrentPropertyValue(property, &available)));
    const bool result = available.vt == VT_BOOL && available.boolVal == VARIANT_TRUE;
    VariantClear(&available);
    return result;
}

// The pattern object of the first control, without UIA's client in between.
template <typename Provider>
ComPtr<Provider> first_control_pattern(void* handle, HWND hwnd, PATTERNID id) {
    ComPtr<Provider> pattern;
    on_window_thread(hwnd, [&] {
        ComPtr<IRawElementProviderFragment> fragment;
        CHECK(SUCCEEDED(static_cast<UiaSession*>(handle)->host_provider.load()->Navigate(
            NavigateDirection_FirstChild, fragment.GetAddressOf())));
        ComPtr<IRawElementProviderSimple> control;
        ComPtr<IUnknown> unknown;
        if (fragment) CHECK(SUCCEEDED(fragment.As(&control)));
        if (control) CHECK(SUCCEEDED(control->GetPatternProvider(id, unknown.GetAddressOf())));
        if (unknown) CHECK(SUCCEEDED(unknown.As(&pattern)));
    });
    CHECK(pattern != nullptr);
    return pattern;
}

// What a client gets for a disabled control. Windows Server 2022 reads
// IsReadOnly first and refuses the write itself, without asking the provider.
bool refuses_disabled_control(HRESULT result) {
    return result == UIA_E_ELEMENTNOTENABLED || result == static_cast<HRESULT>(UIA_E_INVALIDOPERATION);
}

FRAMEWORK_TEST(windows_uia_disabled_range_refuses_set_value) {
    View root;
    auto slider = std::make_unique<TestMeter>();
    auto* slider_view = slider.get();
    slider->set_access_role(View::AccessRole::slider);
    slider->set_access_label("Slider");
    slider_view->set_current_value(0.25);
    root.add_child(std::move(slider));

    with_uia_client(root, [&](IUIAutomation& client, HWND hwnd, void* handle) {
        auto window = window_element(client, hwnd);
        if (!window) return;
        auto element = find_element(client, *window.Get(), UIA_NamePropertyId, L"Slider");
        CHECK(element != nullptr);
        if (!element) return;
        // The pattern is obtained while the slider is enabled, as a client
        // that cached it before the View was disabled would hold it.
        auto pattern = current_pattern<IUIAutomationRangeValuePattern>(
            *element.Get(), UIA_RangeValuePatternId);
        auto provider = first_control_pattern<IRangeValueProvider>(
            handle, hwnd, UIA_RangeValuePatternId);
        if (!pattern || !provider) return;
        CHECK(SUCCEEDED(pattern->SetValue(0.5)));
        double value = 0.0;
        on_window_thread(hwnd, [&] { value = slider_view->get_current_value(); });
        CHECK(value == 0.5);

        on_window_thread(hwnd, [&] { slider_view->set_access_disabled("true"); });
        CHECK(refuses_disabled_control(pattern->SetValue(0.9)));
        on_window_thread(hwnd, [&] {
            CHECK(slider_view->get_current_value() == 0.5);
            CHECK(provider->SetValue(0.9) == UIA_E_ELEMENTNOTENABLED);
            value = slider_view->get_current_value();
        });
        CHECK(value == 0.5);
        BOOL read_only = FALSE;
        CHECK(SUCCEEDED(pattern->get_CurrentIsReadOnly(&read_only)));
        CHECK(read_only == TRUE);
        // A disabled control still serves its value for a reader.
        CHECK(pattern_available(*element.Get(), UIA_IsRangeValuePatternAvailablePropertyId));
    });
}

FRAMEWORK_TEST(windows_uia_disabled_text_refuses_set_value) {
    View root;
    auto field = std::make_unique<TestTextField>();
    auto* field_view = field.get();
    field->set_access_role(View::AccessRole::text_field);
    field->set_access_label("Field");
    field_view->set_text("before");
    root.add_child(std::move(field));

    with_uia_client(root, [&](IUIAutomation& client, HWND hwnd, void* handle) {
        auto window = window_element(client, hwnd);
        if (!window) return;
        auto element = find_element(client, *window.Get(), UIA_NamePropertyId, L"Field");
        CHECK(element != nullptr);
        if (!element) return;
        auto pattern = current_pattern<IUIAutomationValuePattern>(
            *element.Get(), UIA_ValuePatternId);
        auto provider = first_control_pattern<IValueProvider>(handle, hwnd, UIA_ValuePatternId);
        if (!pattern || !provider) return;
        BSTR edited = SysAllocString(L"edited");
        CHECK(SUCCEEDED(pattern->SetValue(edited)));
        SysFreeString(edited);
        std::string text;
        on_window_thread(hwnd, [&] { text = field_view->get_text(); });
        CHECK(text == "edited");

        on_window_thread(hwnd, [&] { field_view->set_access_disabled("true"); });
        BSTR refused = SysAllocString(L"refused");
        CHECK(refuses_disabled_control(pattern->SetValue(refused)));
        SysFreeString(refused);
        on_window_thread(hwnd, [&] {
            CHECK(field_view->get_text() == "edited");
            CHECK(provider->SetValue(L"refused") == UIA_E_ELEMENTNOTENABLED);
            text = field_view->get_text();
        });
        CHECK(text == "edited");
    });
}

FRAMEWORK_TEST(windows_uia_numeric_slider_does_not_advertise_string_value) {
    View root;
    auto slider = std::make_unique<TestMeter>();
    slider->set_access_role(View::AccessRole::slider);
    slider->set_access_label("Numeric slider");
    // A display string must not bring back a string Value pattern whose
    // setter cannot write a numeric control.
    slider->set_access_value("-6 dB");
    root.add_child(std::move(slider));
    with_uia_client(root, [&](IUIAutomation& client, HWND hwnd, void*) {
        auto window = window_element(client, hwnd);
        if (!window) return;
        auto element = find_element(client, *window.Get(), UIA_NamePropertyId,
                                    L"Numeric slider");
        CHECK(element != nullptr);
        if (!element) return;
        CHECK(!pattern_available(*element.Get(), UIA_IsValuePatternAvailablePropertyId));
        CHECK(pattern_available(*element.Get(), UIA_IsRangeValuePatternAvailablePropertyId));
        auto range = current_pattern<IUIAutomationRangeValuePattern>(
            *element.Get(), UIA_RangeValuePatternId);
        if (!range) return;
        BOOL read_only = TRUE;
        CHECK(SUCCEEDED(range->get_CurrentIsReadOnly(&read_only)));
        CHECK(read_only == FALSE);
    });
}

FRAMEWORK_TEST(windows_uia_rebuild_invalidates_clients_when_a_child_disappears) {
    View root;
    auto child = std::make_unique<View>();
    auto* child_view = child.get();
    child->set_access_role(View::AccessRole::button);
    child->set_access_label("Remove me");
    root.add_child(std::move(child));

    with_uia_client(root, [&](IUIAutomation& client, HWND hwnd, void*) {
        auto window = window_element(client, hwnd);
        if (!window) return;
        const auto find_child = [&] {
            return find_element(client, *window.Get(), UIA_NamePropertyId, L"Remove me");
        };
        CHECK(find_child() != nullptr);
        ComPtr<UiaEvents> events;
        events.Attach(new UiaEvents);
        const auto subscribed = client.AddStructureChangedEventHandler(
            window.Get(), TreeScope_Element, nullptr, events.Get());
        CHECK(SUCCEEDED(subscribed));
        if (FAILED(subscribed)) return;

        on_window_thread(hwnd, [&] {
            accessibility_tree_will_change(root);
            root.remove_child(child_view);
            accessibility_tree_changed(root);
        });
        CHECK(events->wait_for(UiaEvents::tree_invalidated) == UiaEvents::tree_invalidated);
        CHECK(!find_child());
        CHECK(SUCCEEDED(client.RemoveStructureChangedEventHandler(window.Get(), events.Get())));
    });
}

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
