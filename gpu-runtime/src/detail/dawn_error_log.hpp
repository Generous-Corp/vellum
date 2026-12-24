#pragma once

// The log limit and the error names every Dawn device layer uses. Vellum's own
// device layer (framework/core/render), which Windows and Linux compile,
// includes this without gpu-runtime's public headers on its path, so nothing
// here may include them.

#include "webgpu/webgpu_cpp.h"

#include <chrono>
#include <cstdint>
#include <mutex>

namespace gpu_runtime::detail {

/// Lets a burst of lines through, then stays quiet until the window has passed,
/// so an error raised by every frame cannot flood the log.
class LogLimiter final {
  public:
    using Clock = std::chrono::steady_clock;
    static constexpr unsigned burst = 8;
    static constexpr auto window = std::chrono::seconds(10);

    struct Decision {
        bool write = false;
        /// Lines dropped since the last one written.
        std::uint64_t dropped = 0;
    };

    Decision admit(Clock::time_point now) {
        std::lock_guard lock(mutex_);
        if (written_ == 0 || now - opened_ >= window) {
            opened_ = now;
            written_ = 0;
        }
        if (written_ == burst) {
            ++dropped_;
            return {};
        }
        ++written_;
        const Decision decision{true, dropped_};
        dropped_ = 0;
        return decision;
    }

  private:
    std::mutex mutex_;
    Clock::time_point opened_{};
    unsigned written_ = 0;
    std::uint64_t dropped_ = 0;
};

constexpr const char* dawn_error_name(wgpu::ErrorType type) {
    switch (type) {
    case wgpu::ErrorType::Validation: return "validation";
    case wgpu::ErrorType::Internal: return "internal";
    case wgpu::ErrorType::OutOfMemory: return "out-of-memory";
    default: return "unknown";
    }
}

} // namespace gpu_runtime::detail
