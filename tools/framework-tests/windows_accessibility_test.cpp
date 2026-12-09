#include "framework_test.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/sdl_window_host.hpp>
#include <vellum/view/text_accessibility.hpp>
#include <vellum/view/view.hpp>

#include "../../framework/core/view/platform/win/accessibility_win_internal.hpp"

#include <UIAutomation.h>
#include <memory>
#include <string_view>
#include <utility>

extern "C" IRawElementProviderSimple* vellum_text_accessibility_lookup_windows(const char* id);

using namespace vellum::view;

namespace {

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

FRAMEWORK_TEST(windows_text_registration_replaces_and_unregisters_the_node) {
    CHECK(accessibility_backend_name() == "windows-uia");
    TextAccessibilityNode node;
    node.id = "windows-accessibility-test";
    node.text = "Initial text";
    register_text_accessibility_node(node);
    auto release = [](IRawElementProviderSimple* provider) { provider->Release(); };
    std::unique_ptr<IRawElementProviderSimple, decltype(release)> original(
        vellum_text_accessibility_lookup_windows(node.id.c_str()), release);

    node.text = "Updated text";
    node.role = TextAccessibilityRole::Button;
    register_text_accessibility_node(node);
    std::unique_ptr<IRawElementProviderSimple, decltype(release)> updated(
        vellum_text_accessibility_lookup_windows(node.id.c_str()), release);

    const auto snapshot = snapshot_accessibility_nodes();
    unregister_text_accessibility_node(node.id);
    std::unique_ptr<IRawElementProviderSimple, decltype(release)> removed(
        vellum_text_accessibility_lookup_windows(node.id.c_str()), release);
    CHECK(!removed);
    CHECK(original != nullptr);
    CHECK(updated.get() == original.get());
    if (updated) {
        VARIANT value{};
        CHECK(updated->GetPropertyValue(UIA_NamePropertyId, &value) == S_OK);
        CHECK(value.vt == VT_BSTR && value.bstrVal &&
              std::wstring_view(value.bstrVal, SysStringLen(value.bstrVal)) == L"Updated text");
        VariantClear(&value);
        CHECK(updated->GetPropertyValue(UIA_ControlTypePropertyId, &value) == S_OK);
        CHECK(value.vt == VT_I4 && value.lVal == UIA_ButtonControlTypeId);
        VariantClear(&value);
    }

    CHECK(snapshot.size() == 1);
    if (snapshot.size() != 1) return;
    CHECK(snapshot.front().id == node.id);
    CHECK(snapshot.front().text == node.text);
    CHECK(snapshot.front().role == node.role);
    CHECK(snapshot_accessibility_nodes().empty());
}

int main() { return framework_test::run_all(); }
