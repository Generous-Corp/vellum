#pragma once

// How far the user has asked a wheel notch to scroll, for the Windows hosts.

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/platform/win_pointer_input.hpp>

namespace vellum::view::win_input {

inline WheelDistance user_wheel_distance(bool horizontal) noexcept {
    UINT lines = 3;
    SystemParametersInfoW(horizontal ? SPI_GETWHEELSCROLLCHARS : SPI_GETWHEELSCROLLLINES, 0, &lines,
                          0);
    return wheel_distance(lines);
}

} // namespace vellum::view::win_input
