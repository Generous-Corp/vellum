#pragma once

// The windows that the Windows tests open. ctest asks for tests that show
// nothing (see test_visibility.hpp), so a parent window is transparent then,
// and lets clicks through: it is visible to Windows but not to the user.

#include "framework_test.hpp"

#include <vellum/platform/test_visibility.hpp>
#include <vellum/platform/win32_sane.hpp>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <optional>
#include <string_view>
#include <vector>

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

/// A window that a test puts in front on purpose.
inline HWND& cover_of_the_test() {
    static HWND cover = nullptr;
    return cover;
}

/// A window of another program at `point` that lies over `window`, or null. A
/// hosted runner may show its setup over the whole desktop, above every
/// topmost window. Says once for each window what was found. Another window of
/// the test itself does not count, because the editor should be over it.
inline HWND window_in_front(HWND window, POINT point) {
    const HWND found = GetAncestor(WindowFromPoint(point), GA_ROOT);
    DWORD process = 0;
    if (!found || found == GetAncestor(window, GA_ROOT) ||
        !GetWindowThreadProcessId(found, &process) ||
        (process == GetCurrentProcessId() && found != cover_of_the_test()))
        return nullptr;
    static HWND last = nullptr;
    if (found != last) {
        char title[100] = "", name[100] = "";
        GetWindowTextA(found, title, sizeof title);
        GetClassNameA(found, name, sizeof name);
        std::printf("  another window is in front: \"%s\", class %s, process %lu\n", title, name,
                    process);
        last = found;
    }
    return found;
}

/// The child of `parent` that a click at `point` on the screen reaches when no
/// other window is in front. As WindowFromPoint does, it passes over windows
/// that are hidden or disabled or that leave the pointer to what is below.
inline HWND child_under(HWND parent, POINT point) {
    for (HWND child = GetWindow(parent, GW_CHILD); child; child = GetWindow(child, GW_HWNDNEXT)) {
        RECT area{};
        GetWindowRect(child, &area);
        if (!IsWindowVisible(child) || !IsWindowEnabled(child) || !PtInRect(&area, point) ||
            SendMessageW(child, WM_NCHITTEST, 0, MAKELPARAM(point.x, point.y)) == HTTRANSPARENT)
            continue;
        return child_under(child, point);
    }
    return parent;
}

/// The window that takes a click at `point`, which is over `window`. Asks
/// Windows as well unless another program's window is there; null when the two
/// answers differ.
inline HWND window_under(HWND window, POINT point) {
    const HWND ours = child_under(GetAncestor(window, GA_ROOT), point);
    if (window_in_front(window, point)) return ours;
    return WindowFromPoint(point) == ours ? ours : nullptr;
}

/// What a top-level window shows, GPU content and child windows included, also
/// when another window is in front.
class WindowPicture {
public:
    explicit WindowPicture(HWND window) : window_(GetAncestor(window, GA_ROOT)) {
        GetWindowRect(window_, &area_);
        const int width = area_.right - area_.left, height = area_.bottom - area_.top;
        BITMAPINFO info{};
        info.bmiHeader.biSize = sizeof info.bmiHeader;
        info.bmiHeader.biWidth = width;
        info.bmiHeader.biHeight = -height;  // the first row is the top one
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        void* bits = nullptr;
        const HDC dc = CreateCompatibleDC(nullptr);
        const HBITMAP bitmap = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &bits, nullptr, 0);
        const HGDIOBJ before = SelectObject(dc, bitmap);
        constexpr UINT render_full_content = 2;  // PW_RENDERFULLCONTENT
        if (bits && PrintWindow(window_, dc, render_full_content)) {
            GdiFlush();
            const auto* pixels = static_cast<const uint32_t*>(bits);
            pixels_.assign(pixels, pixels + static_cast<size_t>(width) * height);
        }
        SelectObject(dc, before);
        DeleteObject(bitmap);
        DeleteDC(dc);
    }

    struct Seen {
        std::optional<uint32_t> window;  ///< 0xRRGGBB, empty when there is no picture
        std::optional<uint32_t> screen;  ///< the same from the screen, unless it is covered

        bool is(uint32_t colour) const {
            return window && close(*window, colour) && (!screen || close(*screen, colour));
        }
        bool is_not(uint32_t colour) const {
            return window && !close(*window, colour) && (!screen || !close(*screen, colour));
        }
        static bool close(uint32_t a, uint32_t b) {
            for (int shift = 0; shift < 24; shift += 8)
                if (std::abs(static_cast<int>(a >> shift & 255) -
                             static_cast<int>(b >> shift & 255)) > 3)
                    return false;
            return true;
        }
    };

    /// The colour at a point of the screen.
    Seen at(POINT point) const {
        Seen seen;
        if (!pixels_.empty() && PtInRect(&area_, point))
            seen.window = pixels_[static_cast<size_t>(point.y - area_.top) *
                                      (area_.right - area_.left) +
                                  (point.x - area_.left)] &
                          0xFFFFFF;
        if (!window_in_front(window_, point)) {
            const HDC dc = GetDC(nullptr);
            const COLORREF colour = GetPixel(dc, point.x, point.y);
            ReleaseDC(nullptr, dc);
            seen.screen = static_cast<uint32_t>(GetRValue(colour)) << 16 |
                          static_cast<uint32_t>(GetGValue(colour)) << 8 | GetBValue(colour);
        }
        return seen;
    }

private:
    HWND window_;
    RECT area_{};
    std::vector<uint32_t> pixels_;
};

inline void print(const char* where, const WindowPicture::Seen& seen) {
    std::printf("  %s: ", where);
    if (seen.window) std::printf("window %06x", static_cast<unsigned>(*seen.window));
    else std::printf("no picture of the window");
    if (seen.screen) std::printf(", screen %06x\n", static_cast<unsigned>(*seen.screen));
    else std::printf(", screen covered\n");
}

} // namespace framework_test
