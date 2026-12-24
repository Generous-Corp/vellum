#pragma once

// When a display-link tick draws, shared by the iOS window and editor hosts.

#include <vellum/render/skia_surface.hpp>

#include <atomic>

namespace vellum::view {

/// Takes this tick's reason to draw: a repaint someone asked for, or a retry of
/// a failed frame that has come due. A new request never waits for the retry
/// delay. A failed frame must not set `requested` again: that would redraw it
/// on every tick, and `retry` could never give up.
inline bool take_frame_request(std::atomic<bool>& requested, render::FrameRetry& retry,
                               render::FrameRetry::Clock::time_point now) {
    const bool retry_due = retry.take_due(now);
    return requested.exchange(false, std::memory_order_relaxed) || retry_due;
}

/// Plans the retry of a frame that did not reach the screen. A frame that always
/// fails is tried a few times and then waits for the next request. A lost device
/// or a lack of memory (`recreate`) can last longer, and nothing else would ask
/// for a frame once it is over, so that is tried without a limit.
inline void settle_retry(render::FrameRetry& retry, render::FrameOutcome outcome,
                         render::FrameRetry::Clock::time_point now) {
    if (outcome == render::FrameOutcome::recreate) retry.cancel();
    retry.finish(outcome, now);
}

/// Draws the next tick and forgets earlier failures. For a new size, scale or
/// parent view, whose frames deserve their full number of retries.
inline void restart_frames(std::atomic<bool>& requested, render::FrameRetry& retry) {
    retry.cancel();
    requested.store(true, std::memory_order_relaxed);
}

}  // namespace vellum::view
