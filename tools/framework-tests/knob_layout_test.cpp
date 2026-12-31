#include <vellum/view/knob_layout.hpp>

#include <cassert>
#include <cmath>
#include <limits>

using vellum::view::KnobLayout;
using vellum::view::KnobLayoutError;

int main() {
    const KnobLayout good{};
    assert(good.validate() == KnobLayoutError::none);
    assert(std::fabs(good.mark_step_degrees() - 7.5f) < 1.0e-5f);
    assert(std::fabs(good.grip_step_degrees() - 15.0f) < 1.0e-5f);
    assert(std::fabs(good.angle_for_normalized(0.5f) - 150.0f) < 1.0e-5f);
    assert(std::fabs(good.normalized_for_angle(150.0f) - 0.5f) < 1.0e-5f);

    KnobLayout uneven = good;
    uneven.mark_count = 40;
    assert(uneven.validate() == KnobLayoutError::grip_alignment);
    uneven.uneven_grips = true;
    assert(uneven.validate() == KnobLayoutError::none);

    KnobLayout overlap = good;
    overlap.cap_radius = 1.1f;
    assert(overlap.validate() == KnobLayoutError::cap_outside_ring);

    KnobLayout nonfinite = good;
    nonfinite.ring_radius = std::numeric_limits<float>::infinity();
    assert(nonfinite.validate() == KnobLayoutError::cap_outside_ring);
    nonfinite = good;
    nonfinite.cap_radius = std::numeric_limits<float>::infinity();
    assert(nonfinite.validate() == KnobLayoutError::cap_outside_ring);
    return 0;
}
