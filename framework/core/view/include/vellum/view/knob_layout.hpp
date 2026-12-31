#pragma once

/// @file knob_layout.hpp
/// One source of truth for rotary artwork geometry and hit testing.

#include <algorithm>
#include <cmath>
#include <cstdint>

namespace vellum::view {

enum class KnobLayoutError : std::uint8_t {
    none,
    invalid_sweep,
    invalid_mark_count,
    invalid_grip_count,
    grip_alignment,
    cap_outside_ring,
};

/// Geometry shared by a knob renderer, its generated artwork, and hit testing.
/// Angles are degrees. Marks span the configured sweep, while grips are placed
/// around a full turn so the grip alignment can be checked independently.
struct KnobLayout {
    float sweep_degrees = 300.0f;
    int mark_count = 41;
    int grip_count = 24;
    float ring_radius = 1.0f;
    float cap_radius = 0.9f;
    bool uneven_grips = false;

    float mark_step_degrees() const noexcept {
        return mark_count > 1 ? sweep_degrees / static_cast<float>(mark_count - 1) : 0.0f;
    }

    float grip_step_degrees() const noexcept {
        return grip_count > 0 ? 360.0f / static_cast<float>(grip_count) : 0.0f;
    }

    KnobLayoutError validate() const noexcept {
        if (!(sweep_degrees > 0.0f) || !std::isfinite(sweep_degrees))
            return KnobLayoutError::invalid_sweep;
        if (mark_count < 2)
            return KnobLayoutError::invalid_mark_count;
        if (grip_count < 1)
            return KnobLayoutError::invalid_grip_count;
        if (!std::isfinite(ring_radius) || !std::isfinite(cap_radius)
            || !(cap_radius >= 0.0f) || !(ring_radius >= cap_radius))
            return KnobLayoutError::cap_outside_ring;
        if (uneven_grips)
            return KnobLayoutError::none;

        const float mark_step = mark_step_degrees();
        const float grip_step = grip_step_degrees();
        const float mark_steps = grip_step / mark_step;
        const float nearest = std::round(mark_steps);
        return std::fabs(mark_steps - nearest) <= 1.0e-4f
            ? KnobLayoutError::none
            : KnobLayoutError::grip_alignment;
    }

    float angle_for_normalized(float normalized) const noexcept {
        return std::clamp(normalized, 0.0f, 1.0f) * sweep_degrees;
    }

    float normalized_for_angle(float angle_degrees) const noexcept {
        if (!(sweep_degrees > 0.0f))
            return 0.0f;
        return std::clamp(angle_degrees / sweep_degrees, 0.0f, 1.0f);
    }
};

}  // namespace vellum::view
