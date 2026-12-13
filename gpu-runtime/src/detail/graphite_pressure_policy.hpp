#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>

namespace vellum::detail {

enum class GraphiteEvent { clean_frame, out_of_memory, device_lost };

struct GraphiteAction {
    bool report_oom = false;
    bool purge = false;
    bool retry = false;
    bool rebuild = false;
};

// Call only for completed frames and pressure events. Readback and drain submits
// can report pressure, but must not count as healthy editor frames.
class GraphitePressurePolicy {
public:
    static constexpr unsigned recovery_frames = 120;
    static constexpr unsigned max_level = 2;

    constexpr GraphiteAction observe(GraphiteEvent event) {
        if (event == GraphiteEvent::out_of_memory) {
            clean_frames_ = 0;
            if (level_ < max_level) ++level_;
            return {.report_oom = true, .purge = true, .retry = true};
        }
        if (event == GraphiteEvent::device_lost) {
            clean_frames_ = 0;
            return {.retry = true, .rebuild = true};
        }
        if (level_ != 0 && ++clean_frames_ == recovery_frames) {
            --level_;
            clean_frames_ = 0;
        }
        return {};
    }

    constexpr unsigned level() const { return level_; }
    constexpr std::size_t budget(std::size_t share) const { return share >> level_; }
    constexpr bool skip_optional_effects() const { return level_ != 0; }
    constexpr float offscreen_scale() const {
        return level_ == 0 ? 1.0F : level_ == 1 ? 0.75F : 0.5F;
    }

private:
    unsigned level_ = 0;
    unsigned clean_frames_ = 0;
};

inline constexpr std::size_t graphite_process_budget = 512U * 1024U * 1024U;

class GraphiteBudgetPool {
public:
    static constexpr std::size_t renderer_budget = 64U * 1024U * 1024U;

    bool try_reserve() noexcept {
        auto reserved = reserved_.load(std::memory_order_relaxed);
        while (reserved < graphite_process_budget) {
            if (reserved_.compare_exchange_weak(reserved, reserved + renderer_budget,
                                                std::memory_order_relaxed))
                return true;
        }
        return false;
    }

    void release() noexcept {
        reserved_.fetch_sub(renderer_budget, std::memory_order_relaxed);
    }

    std::uint64_t next_id() noexcept {
        return next_id_.fetch_add(1, std::memory_order_relaxed);
    }

private:
    static_assert(graphite_process_budget % renderer_budget == 0);
    std::atomic<std::size_t> reserved_{0};
    std::atomic<std::uint64_t> next_id_{1};
};

} // namespace vellum::detail
