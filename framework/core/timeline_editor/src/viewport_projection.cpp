#include <vellum/timeline_editor/viewport_projection.hpp>

#include <algorithm>
#include <cmath>
#include <limits>

namespace vellum::timeline_editor {

runtime::Result<TickProjection, ViewportProjectionError>
TickProjection::create(timeline::TickPosition visible_start,
                       timeline::TickDuration visible_duration, PixelSpan pixels) noexcept {
    if (!std::isfinite(pixels.origin) || !std::isfinite(pixels.extent))
        return runtime::Err(ViewportProjectionError::NonFinitePixelSpan);
    if (pixels.extent <= 0.0f)
        return runtime::Err(ViewportProjectionError::NonPositivePixelExtent);
    if (visible_duration.value <= 0)
        return runtime::Err(ViewportProjectionError::NonPositiveTickDuration);
    if (visible_start.value > std::numeric_limits<std::int64_t>::max() - visible_duration.value)
        return runtime::Err(ViewportProjectionError::TickRangeOverflow);
    return runtime::Ok(TickProjection(visible_start, visible_duration, pixels));
}

float TickProjection::x_at(timeline::TickPosition tick) const noexcept {
    const auto offset = static_cast<double>(tick.value) - static_cast<double>(visible_start_.value);
    return pixels_.origin + static_cast<float>(offset * pixels_.extent /
                                               static_cast<double>(visible_duration_.value));
}

timeline::TickPosition TickProjection::tick_at(float x) const noexcept {
    if (!std::isfinite(x))
        return visible_start_;
    const auto normalized = (static_cast<double>(x) - pixels_.origin) /
                           static_cast<double>(pixels_.extent);
    const auto clamped = std::clamp(normalized, 0.0, 1.0);
    const auto offset = static_cast<double>(visible_duration_.value) * clamped;
    const auto duration = static_cast<double>(visible_duration_.value);
    if (offset >= duration)
        return visible_end();
    const auto rounded = std::llround(offset);
    const auto bounded = std::min<std::int64_t>(rounded, visible_duration_.value);
    return {visible_start_.value + bounded};
}

runtime::Result<PitchProjection, ViewportProjectionError>
PitchProjection::create(std::uint8_t lowest_pitch, std::uint8_t highest_pitch,
                         PixelSpan pixels) noexcept {
    if (!std::isfinite(pixels.origin) || !std::isfinite(pixels.extent))
        return runtime::Err(ViewportProjectionError::NonFinitePixelSpan);
    if (pixels.extent <= 0.0f)
        return runtime::Err(ViewportProjectionError::NonPositivePixelExtent);
    if (lowest_pitch > highest_pitch || highest_pitch > 127)
        return runtime::Err(ViewportProjectionError::InvalidPitchRange);
    return runtime::Ok(PitchProjection(lowest_pitch, highest_pitch, pixels));
}

float PitchProjection::row_height() const noexcept {
    return pixels_.extent / static_cast<float>(highest_pitch_ - lowest_pitch_ + 1);
}

float PitchProjection::y_at(std::uint8_t pitch) const noexcept {
    const auto clamped = std::clamp(pitch, lowest_pitch_, highest_pitch_);
    const auto row = static_cast<float>(highest_pitch_ - clamped);
    return pixels_.origin + (row + 0.5f) * row_height();
}

std::uint8_t PitchProjection::pitch_at(float y) const noexcept {
    if (!std::isfinite(y))
        return lowest_pitch_;
    const auto row = std::floor((y - pixels_.origin) / row_height());
    const auto max_row = static_cast<float>(highest_pitch_ - lowest_pitch_);
    const auto clamped = std::clamp(row, 0.0f, max_row);
    return static_cast<std::uint8_t>(highest_pitch_ - static_cast<std::uint8_t>(clamped));
}

} // namespace vellum::timeline_editor
