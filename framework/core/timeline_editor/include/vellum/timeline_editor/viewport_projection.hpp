#pragma once

#include <cstdint>

#include <vellum/runtime/result.hpp>
#include <vellum/timeline/types.hpp>

namespace vellum::timeline_editor {

struct PixelSpan {
    float origin = 0.0f;
    float extent = 0.0f;
    constexpr bool operator==(const PixelSpan&) const = default;
};

enum class ViewportProjectionError : std::uint8_t {
    NonFinitePixelSpan,
    NonPositivePixelExtent,
    NonPositiveTickDuration,
    TickRangeOverflow,
    InvalidPitchRange,
};

class TickProjection {
  public:
    static runtime::Result<TickProjection, ViewportProjectionError>
    create(timeline::TickPosition visible_start, timeline::TickDuration visible_duration,
           PixelSpan pixels) noexcept;

    [[nodiscard]] float x_at(timeline::TickPosition tick) const noexcept;
    [[nodiscard]] timeline::TickPosition tick_at(float x) const noexcept;

    constexpr timeline::TickPosition visible_start() const noexcept { return visible_start_; }
    constexpr timeline::TickDuration visible_duration() const noexcept { return visible_duration_; }
    constexpr timeline::TickPosition visible_end() const noexcept {
        return {visible_start_.value + visible_duration_.value};
    }
    constexpr PixelSpan pixels() const noexcept { return pixels_; }

  private:
    constexpr TickProjection(timeline::TickPosition start, timeline::TickDuration duration,
                             PixelSpan pixels) noexcept
        : visible_start_(start), visible_duration_(duration), pixels_(pixels) {}

    timeline::TickPosition visible_start_{};
    timeline::TickDuration visible_duration_{};
    PixelSpan pixels_{};
};

class PitchProjection {
  public:
    static runtime::Result<PitchProjection, ViewportProjectionError>
    create(std::uint8_t lowest_pitch, std::uint8_t highest_pitch, PixelSpan pixels) noexcept;

    [[nodiscard]] float y_at(std::uint8_t pitch) const noexcept;
    [[nodiscard]] std::uint8_t pitch_at(float y) const noexcept;
    [[nodiscard]] float row_height() const noexcept;

    constexpr std::uint8_t lowest_pitch() const noexcept { return lowest_pitch_; }
    constexpr std::uint8_t highest_pitch() const noexcept { return highest_pitch_; }
    constexpr PixelSpan pixels() const noexcept { return pixels_; }

  private:
    constexpr PitchProjection(std::uint8_t lowest_pitch, std::uint8_t highest_pitch,
                              PixelSpan pixels) noexcept
        : lowest_pitch_(lowest_pitch), highest_pitch_(highest_pitch), pixels_(pixels) {}

    std::uint8_t lowest_pitch_ = 0;
    std::uint8_t highest_pitch_ = 127;
    PixelSpan pixels_{};
};

} // namespace vellum::timeline_editor
