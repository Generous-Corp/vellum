#pragma once

// Tries a host's GPU start again after it failed. The window and editor hosts share it.

#include <vellum/render/skia_surface.hpp>

#include <cstdlib>
#include <utility>

namespace vellum::render {

/// Starts a host's GPU, and again a few times when that fails. Without the
/// retries one failed start would leave the host blank for as long as it lives.
/// The tries are as many and as far apart as FrameRetry's. Main thread only.
class GpuStart {
public:
    using Clock = FrameRetry::Clock;

    /// Runs `start`, which returns whether the GPU can draw now.
    template <class Start>
    bool attempt(Clock::time_point now, Start&& start) {
        const bool started = ++attempts_ > failures_for_testing() && std::forward<Start>(start)();
        retry_.finish(started ? FrameOutcome::presented : FrameOutcome::failed, now);
        return started;
    }
    /// Whether a failed start will be tried again.
    bool pending() const { return retry_.pending(); }
    /// Whether to try again now.
    bool take_due(Clock::time_point now) { return retry_.take_due(now); }
    /// Allows a full number of tries again, for a host that is shown or becomes active.
    void allow_retries(Clock::time_point now) {
        retry_.cancel();
        retry_.finish(FrameOutcome::failed, now);
    }

private:
    // VELLUM_TEST_GPU_STARTS_FAIL=N makes each host's first N starts fail.
    static unsigned long failures_for_testing() {
        const char* count = std::getenv("VELLUM_TEST_GPU_STARTS_FAIL");
        return count ? std::strtoul(count, nullptr, 10) : 0;
    }

    FrameRetry retry_;
    unsigned long attempts_ = 0;
};

}  // namespace vellum::render
