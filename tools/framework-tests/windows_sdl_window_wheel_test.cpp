// What a wheel turn does in the SDL window on Windows: as far as the user has
// set, as in the plug-in editor's window. The real host runs its own event loop
// in a window that is never shown, and Windows' own message reaches it.

// timing-stress-exempt: the loop is counted in ticks; no check depends on how long anything took.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/sdl_window_host.hpp>
#include <vellum/view/view.hpp>

#include <cmath>
#include <memory>
#include <vector>

using namespace vellum::view;

namespace {

std::vector<MouseEvent> turn_wheel(UINT message, short delta) {
    View root;
    root.set_bounds({0, 0, 240, 160});
    std::vector<MouseEvent> heard;
    auto child = std::make_unique<View>();
    child->on_pointer_event = [&heard](const MouseEvent& event) {
        if (event.is_wheel) heard.push_back(event);
    };
    framework_test::place(*child, {0, 0, 240, 160});
    root.add_child(std::move(child));
    SdlWindowHost::Options options;
    options.width = 240;
    options.height = 160;
    options.visible = false;
    auto host = SdlWindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return heard;
    const auto window = static_cast<HWND>(host->native_content_view_handle());
    CHECK(window != nullptr);
    if (!window) return heard;
    int ticks = 0;
    host->set_idle_callback([&] {
        ++ticks;
        if (ticks == 2) PostMessageW(window, message, MAKEWPARAM(0, delta), 0);
        if (ticks >= 6) PostMessageW(window, WM_CLOSE, 0, 0);
    });
    host->run_event_loop();
    CHECK(ticks >= 6);
    CHECK(!IsWindowVisible(window));
    host.reset();
    return heard;
}

FRAMEWORK_TEST(a_wheel_turn_scrolls_the_sdl_window_as_far_as_the_user_set) {
    for (const bool horizontal : {false, true}) {
        UINT lines = 0;
        CHECK(SystemParametersInfoW(
            horizontal ? SPI_GETWHEELSCROLLCHARS : SPI_GETWHEELSCROLLLINES, 0, &lines, 0));
        // A notch, and a third of one as a trackpad sends it. Up is positive.
        for (const short delta : {short{120}, short{-40}}) {
            const auto heard = turn_wheel(horizontal ? WM_MOUSEHWHEEL : WM_MOUSEWHEEL, delta);
            CHECK(heard.size() == 1);
            if (heard.size() != 1) continue;
            const MouseEvent& event = heard.front();
            const float notches = (horizontal ? delta : -delta) / 120.0f;
            CHECK(!event.scroll_precise);
            CHECK((horizontal ? event.scroll_delta_y : event.scroll_delta_x) == 0);
            CHECK(event.scroll_by_page == (lines == WHEEL_PAGESCROLL));
            if (event.scroll_by_page) continue;
            const float pixels =
                horizontal ? event.scroll_pixels_x(240) : event.scroll_pixels_y(160);
            CHECK(std::abs(pixels - notches * static_cast<float>(lines) * 100.0f / 3.0f) < 0.01f);
        }
    }
}

} // namespace

int main() { return framework_test::run_all(); }
