// A test process keeps its SDL windows off the user's screen: the real window is
// shown, as far as Windows and the host know, but beside every monitor,
// transparent, and without becoming the active one.
//
// The setting comes from ctest, in the process's own environment: the host is in
// a DLL with a C runtime of its own, which does not see a later _putenv_s().

#include "windows_test_window.hpp"

#include <vellum/view/sdl_window_host.hpp>
#include <vellum/view/view.hpp>

#include <memory>

using namespace vellum::view;

namespace {

bool on_a_monitor(HWND window) {
    return MonitorFromWindow(window, MONITOR_DEFAULTTONULL) != nullptr;
}

bool is_transparent(HWND window) {
    BYTE alpha = 255;
    DWORD flags = 0;
    return (GetWindowLongPtrW(window, GWL_EXSTYLE) & WS_EX_LAYERED) &&
           GetLayeredWindowAttributes(window, nullptr, &alpha, &flags) && (flags & LWA_ALPHA) &&
           alpha == 0;
}

struct Window {
    View root;
    std::unique_ptr<SdlWindowHost> host;
    HWND handle = nullptr;

    explicit Window(bool visible) {
        root.set_bounds({0, 0, 240, 160});
        SdlWindowHost::Options options;
        options.width = 240;
        options.height = 160;
        options.visible = visible;
        host = SdlWindowHost::create(root, options);
        CHECK(host != nullptr);
        if (host) handle = static_cast<HWND>(host->native_content_view_handle());
        CHECK(handle != nullptr);
    }
};

FRAMEWORK_TEST(a_window_of_a_test_stays_off_the_screen) {
    if (!vellum::platform::test_windows_offscreen()) {
        framework_test::skip_case("a person asked for visible windows");
        return;
    }
    Window window(true);
    if (!window.handle) return;
    const auto check = [&] {
        CHECK(IsWindowVisible(window.handle));
        CHECK(!on_a_monitor(window.handle));
        CHECK(is_transparent(window.handle));
        CHECK(GetActiveWindow() != window.handle);
    };
    check();
    window.host->hide();
    CHECK(!IsWindowVisible(window.handle));
    window.host->show();
    check();
    window.host->request_content_size(300, 200);
    check();
}

FRAMEWORK_TEST(a_window_that_is_not_wanted_is_not_shown) {
    Window window(false);
    CHECK(!IsWindowVisible(window.handle));
    if (window.host) window.host->show();
    CHECK(!IsWindowVisible(window.handle));
}

// Without the setting the same window is on a monitor and opaque.
FRAMEWORK_TEST(an_ordinary_window_is_on_the_screen) {
    if (!framework_test::on_a_hosted_runner()) {
        framework_test::skip_case("this case shows a window");
        return;
    }
    CHECK(!vellum::platform::test_windows_offscreen());
    Window window(true);
    CHECK(IsWindowVisible(window.handle));
    CHECK(on_a_monitor(window.handle));
    CHECK(!is_transparent(window.handle));
}

} // namespace

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
