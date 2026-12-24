#include "../../src/sdl_wheel.hpp"

#ifdef VELLUM_SDL_READS_NATIVE_WHEEL

#import <AppKit/AppKit.h>

#include <cmath>

namespace vellum::view {

std::optional<SdlWheel> native_wheel_behind(const SDL_MouseWheelEvent& event) {
    if (!NSThread.isMainThread) return std::nullopt;
    NSEvent* native = NSApp.currentEvent;
    if (native == nil || native.type != NSEventTypeScrollWheel) return std::nullopt;
    const bool precise = native.hasPreciseScrollingDeltas == YES;
    const double dx = native.scrollingDeltaX;
    const double dy = native.scrollingDeltaY;
    // The application's current event may be an earlier one, so it has to give
    // the values SDL reports: a tenth of the points, or whole lines, rounded up.
    const auto ticks = [precise](double delta) {
        if (precise) return delta * 0.1;
        return delta > 0 ? std::ceil(delta) : std::floor(delta);
    };
    constexpr double close = 1e-3;
    if (std::abs(event.x + ticks(dx)) > close || std::abs(event.y - ticks(dy)) > close)
        return std::nullopt;
    SdlWheel wheel;
    wheel.x = static_cast<float>(-dx);
    wheel.y = static_cast<float>(-dy);
    wheel.attributes.precise = precise;
    return wheel;
}

} // namespace vellum::view

#endif
