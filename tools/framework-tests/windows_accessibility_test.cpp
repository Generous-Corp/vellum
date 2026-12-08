#include "framework_test.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/text_accessibility.hpp>
#include <vellum/view/view.hpp>

#include <UIAutomation.h>
#include <memory>
#include <string_view>
#include <utility>

extern "C" IRawElementProviderSimple* vellum_text_accessibility_lookup_windows(const char* id);

using namespace vellum::view;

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
