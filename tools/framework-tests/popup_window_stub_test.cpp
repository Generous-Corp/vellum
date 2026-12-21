// The popup backend for platforms without popup windows: opening a popup
// reports that none exists, so callers fall back to their in-window path.

#include "framework_test.hpp"

#include <vellum/platform/main_thread.hpp>
#include <vellum/platform/popup_window.hpp>

namespace {

using namespace vellum::platform;

FRAMEWORK_TEST(opening_a_popup_returns_no_window_and_never_dismisses) {
    MainThreadScope scope;
    int dismissed = 0;
    PopupWindowOptions options;
    options.width = 120;
    options.height = 80;
    auto popup = PopupWindow::open(scope, options, [&](PopupDismissReason) { ++dismissed; });
    CHECK(popup == nullptr);
    CHECK(dismissed == 0);
}

}  // namespace

int main() {
    return framework_test::run_all();
}
