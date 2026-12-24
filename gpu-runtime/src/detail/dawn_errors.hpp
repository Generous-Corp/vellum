#pragma once

// What a device does with the errors Dawn reports outside any error scope.
// Out-of-memory has its own path in each device's callback and never comes here.

#include <gpu_runtime/gpu_diagnostics.hpp>

#include "log.hpp"

#include "webgpu/webgpu_cpp.h"

#include <atomic>
#include <chrono>
#include <cstdint>
#include <mutex>
#include <string_view>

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

/// One device's uncaptured errors. Dawn may report from any thread.
class DawnErrors final {
  public:
    void report(const char* owner, wgpu::ErrorType type, std::string_view message) {
        if (type == wgpu::ErrorType::Validation || type == wgpu::ErrorType::Internal)
            rejected_.fetch_add(1, std::memory_order_release);
        emit_gpu_diagnostic(GpuDiagnosticSeverity::error, "dawn.uncaptured_error", message);
        const auto decision = limiter_.admit(LogLimiter::Clock::now());
        if (!decision.write) return;
        if (decision.dropped != 0)
            log_error("{}: {} more WebGPU errors were not logged", owner, decision.dropped);
        log_error("{}: WebGPU {} error: {}", owner, dawn_error_name(type), message);
    }

    /// Validation and internal errors so far. Dawn drops the work that raised
    /// one, so a submission during which this grew did not draw.
    std::uint64_t rejected() const noexcept { return rejected_.load(std::memory_order_acquire); }

  private:
    std::atomic<std::uint64_t> rejected_{0};
    LogLimiter limiter_;
};

} // namespace gpu_runtime::detail
