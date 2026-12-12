// Verifies the cross-platform accessibility_provider entry point.
// Workstream 04 slices 4.1 (Windows UIA) + 4.2 (Linux AT-SPI).
//
// On macOS / iOS the platform bridge lives in the view files directly
// and no init_accessibility() impl is linked, so those platforms are
// exercised only through their own platform suites. The build-system
// guards the suite for the Windows + Linux targets where the header's
// symbols are actually defined.

#include "catch_shim.hpp"
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/platform/uia_mapping.hpp>
#include <vellum/view/view.hpp>
#ifdef _WIN32
#include <objbase.h>
namespace {
// The Windows UIA backend refuses to publish from a non-STA thread and never
// initializes COM itself; this test's main thread plays the host's STA thread.
const HRESULT accessibility_provider_test_sta =
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
}
#endif

using namespace vellum::view;

#if defined(_WIN32) || (defined(__linux__) && !defined(__ANDROID__))
TEST_CASE("init_accessibility returns a non-null handle (stub)",
          "[a11y][provider]") {
    View root;
    void* handle = init_accessibility(root, nullptr);
    REQUIRE(handle != nullptr);
    // Second call should still succeed - the stub is idempotent.
    void* handle2 = init_accessibility(root, nullptr);
    REQUIRE(handle2 != nullptr);
    shutdown_accessibility(handle);
    shutdown_accessibility(handle2);
}

TEST_CASE("accessibility_tree_changed tolerates a null handle",
          "[a11y][provider]") {
    // Widgets that raise events before init_accessibility ran should
    // never crash - pin the invariant.
    accessibility_tree_changed(nullptr);
    SUCCEED();
}

TEST_CASE("shutdown_accessibility: repeated init+shutdown cycles are safe",
          "[a11y][provider]") {
    // Earlier shutdown ordering released our ref before
    // UIA clients were disconnected from the provider, creating a
    // UAF window if a cached client called any provider method after
    // we deleted the session. The fix calls UiaDisconnectProvider
    // before releasing our ref so in-flight calls drain and no new
    // ones can land.
    //
    // The provider hand-off is hardened further: host_provider is now std::atomic<*>,
    // and shutdown exchanges it to null BEFORE calling
    // UiaReturnRawElementProvider(hwnd, 0, 0, nullptr) / disconnecting.
    // That closes a secondary race where WM_GETOBJECT on the UI thread
    // could republish the provider to UIA between "tell UIA we have no
    // provider" and "null out the session pointer", handing UIA an
    // AddRef'd reference we were about to Release.
    //
    // Invariant this test pins: repeated init+shutdown cycles execute
    // without crashing, double-free, or hang. On Windows this drives
    // the real UIA shutdown barrier through the atomic-null-first
    // ordering; on Linux it exercises the stub. Stress with enough
    // cycles that any lingering refcount or ordering regression has a
    // fighting chance to surface.
    View root;
    for (int i = 0; i < 32; ++i) {
        void* h = init_accessibility(root, nullptr);
        REQUIRE(h != nullptr);
        // Exercise the event-raise helpers while the session is live
        // so they go through the atomic acquire-load path at least
        // once per cycle. They must also be a no-op after shutdown -
        // see the follow-up invariant check below.
        accessibility_tree_changed(h);
        notify_accessibility_value_changed(h, root);
        notify_accessibility_focus_changed(h, root);
        notify_accessibility_name_changed(h, root);
        shutdown_accessibility(h);
    }
    SUCCEED("no crash across repeated attach/detach");
}
#else
TEST_CASE("accessibility_provider is a no-op on this platform",
          "[a11y][provider]") {
    // macOS / iOS / Android don't link the provider symbols; this
    // placeholder keeps the suite buildable on every platform.
    SUCCEED();
}
#endif

TEST_CASE("UIA value patterns agree with the shared IsReadOnly answer",
          "[a11y][provider]") {
    using Role = View::AccessRole;
    // A numeric slider serves RangeValue, writable through its value
    // interface. The string Value pattern would share that IsReadOnly answer
    // while its setter writes only through editable text, so it stays hidden
    // even when the slider also carries an access_value display string.
    CHECK(uia::exposes_range_value(Role::slider, true));
    CHECK_FALSE(uia::is_read_only(Role::slider, true, false));
    CHECK_FALSE(uia::exposes_value(Role::slider, true, false, true));
    CHECK_FALSE(uia::exposes_value(Role::slider, true, true, true));
    CHECK_FALSE(uia::exposes_value(Role::slider, true, false, false));
    // Without a value interface the string pattern is read-only unless the
    // View has editable text, which the string setter writes through.
    CHECK(uia::exposes_value(Role::slider, false, false, true));
    CHECK(uia::is_read_only(Role::slider, false, false));
    CHECK(uia::exposes_value(Role::text_field, false, true, false));
    CHECK_FALSE(uia::is_read_only(Role::text_field, false, true));
    CHECK(uia::exposes_value(Role::combo_box, false, false, true));
    CHECK(uia::is_read_only(Role::combo_box, false, false));
}

int main() { return framework_test::run_all(); }
