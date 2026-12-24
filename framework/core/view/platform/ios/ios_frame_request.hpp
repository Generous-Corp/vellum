#pragma once

// When a display-link tick draws or starts the GPU, shared by the iOS window and
// editor hosts.

#include <vellum/render/skia_surface.hpp>

#include <atomic>
#include <cstdlib>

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

/// Draws the next tick and forgets earlier failures. For a new size, scale or
/// parent view, whose frames deserve their full number of retries.
inline void restart_frames(std::atomic<bool>& requested, render::FrameRetry& retry) {
    retry.cancel();
    requested.store(true, std::memory_order_relaxed);
}

/// Starts a host's GPU, and again a few times when that fails. Without the
/// retries one failed start would leave the host blank for as long as it lives.
class GpuStart {
  public:
    using Clock = render::FrameRetry::Clock;

    /// Runs `start`, which returns whether the GPU can draw now.
    template <class Start>
    bool attempt(Clock::time_point now, Start&& start) {
        const bool started = ++attempts_ > failures_for_testing() && start();
        retry_.finish(started ? render::FrameOutcome::presented : render::FrameOutcome::failed, now);
        return started;
    }
    /// Whether a failed start should be tried again now.
    bool take_due(Clock::time_point now) { return retry_.take_due(now); }
    /// Allows a full number of tries again, for a host that becomes active.
    void allow_retries(Clock::time_point now) {
        retry_.cancel();
        retry_.finish(render::FrameOutcome::failed, now);
    }

  private:
    // VELLUM_TEST_GPU_STARTS_FAIL=N makes each host's first N starts fail.
    static unsigned long failures_for_testing() {
        const char* count = std::getenv("VELLUM_TEST_GPU_STARTS_FAIL");
        return count ? std::strtoul(count, nullptr, 10) : 0;
    }

    render::FrameRetry retry_;
    unsigned long attempts_ = 0;
};

}  // namespace vellum::view
