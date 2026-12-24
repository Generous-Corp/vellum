#pragma once

// The windows that the Windows tests open. ctest asks for tests that show
// nothing (see test_visibility.hpp), so a parent window is transparent then,
// and lets clicks through: it is visible to Windows but not to the user.

#include "framework_test.hpp"

#include <vellum/platform/test_visibility.hpp>
#include <vellum/platform/win32_sane.hpp>

#include <cstdlib>
#include <string_view>

namespace framework_test {

/// Nobody works at a runner that GitHub hosts; a self-hosted one may be
/// somebody's machine.
inline bool on_a_hosted_runner() {
    const char* runner = std::getenv("RUNNER_ENVIRONMENT");
    return runner && std::string_view(runner) == "github-hosted";
}

/// Whether a test may show windows, for one that reads colours back from the
/// screen or finds a window under a point.
inline bool may_use_the_screen() {
    return !vellum::platform::test_windows_offscreen() || on_a_hosted_runner();
}

/// Runs every case, or none on a screen that somebody may be working at.
inline int run_all_on_the_screen() {
    if (may_use_the_screen()) return run_all();
    std::printf("SKIP this test shows windows; set VELLUM_TEST_SHOW_WINDOWS=1 to run it\n");
    return 77;
}

/// Call it before the window is shown.
inline void make_transparent(HWND window) {
    SetWindowLongPtrW(window, GWL_EXSTYLE,
                      GetWindowLongPtrW(window, GWL_EXSTYLE) | WS_EX_LAYERED | WS_EX_TRANSPARENT |
                          WS_EX_TOOLWINDOW);
    SetLayeredWindowAttributes(window, 0, 0, LWA_ALPHA);
}

/// An active window for an editor to be opened in.
inline HWND open_parent_window(const wchar_t* window_class, int width, int height) {
    HWND window = CreateWindowExW(0, window_class, L"editor parent", WS_OVERLAPPEDWINDOW, 40, 40,
                                  width, height, nullptr, nullptr, GetModuleHandleW(nullptr),
                                  nullptr);
    if (vellum::platform::test_windows_offscreen()) make_transparent(window);
    ShowWindow(window, SW_SHOWNOACTIVATE);
    // Of this thread's windows. It takes nothing from the program in front.
    SetActiveWindow(window);
    return window;
}

} // namespace framework_test
