#pragma once

/// Turns separate button presses into a click count, for window systems that
/// report each press alone.

#include <cstdint>
#include <cstdlib>

#include <vellum/view/input_events.hpp>

namespace vellum::view {

class ClickCounter {
public:
    /// How close two presses must be to belong together. The host asks its
    /// platform for these; the distances are native pixels from one press to
    /// the next.
    struct Limits {
        std::uint32_t interval_ms = 500;
        int distance_x = 2;
        int distance_y = 2;
    };

    /// Counts a press at a native pixel position: 1 for a single click, 2 for
    /// the second press of a double click, and so on. `time_ms` is the
    /// platform's event time, which may wrap at 32 bits. A press of another
    /// button, or one too late or too far away, starts again at 1.
    int press(MouseButton button, std::uint32_t time_ms, int x, int y, const Limits& limits) {
        const bool continues = count_ > 0 && button == button_ &&
                               time_ms - time_ms_ <= limits.interval_ms &&
                               std::abs(x - x_) <= limits.distance_x &&
                               std::abs(y - y_) <= limits.distance_y;
        count_ = continues ? count_ + 1 : 1;
        button_ = button;
        time_ms_ = time_ms;
        x_ = x;
        y_ = y;
        return count_;
    }

    /// The next press starts a new count.
    void reset() { count_ = 0; }

private:
    MouseButton button_ = MouseButton::none;
    std::uint32_t time_ms_ = 0;
    int x_ = 0;
    int y_ = 0;
    int count_ = 0;
};

}  // namespace vellum::view
