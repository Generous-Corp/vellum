#include <vellum/timeline_editor/hit_test.hpp>
#include <vellum/timeline_editor/viewport_projection.hpp>

#include <cassert>
#include <cmath>
#include <limits>
#include <vector>

using namespace vellum::timeline;
using namespace vellum::timeline_editor;

int main() {
    auto time = TickProjection::create({100}, {400}, {20.0f, 800.0f});
    assert(time);
    assert(std::abs(time->x_at({300}) - 420.0f) < 0.001f);
    assert(time->tick_at(20.0f).value == 100);
    assert(time->tick_at(820.0f).value == 500);
    assert(time->tick_at(-100.0f).value == 100);
    assert(!TickProjection::create({0}, {0}, {0.0f, 1.0f}));

    auto extreme_time = TickProjection::create(
        {std::numeric_limits<std::int64_t>::min()},
        {std::numeric_limits<std::int64_t>::max()}, {0.0f, 1.0f});
    assert(extreme_time);
    assert(std::abs(extreme_time->x_at({std::numeric_limits<std::int64_t>::max()}) - 2.0f) < 0.001f);
    assert(extreme_time->tick_at(1.0f).value == -1);

    auto pitch = PitchProjection::create(36, 60, {4.0f, 250.0f});
    assert(pitch);
    assert(pitch->row_height() > 0.0f);
    assert(pitch->pitch_at(pitch->y_at(60)) == 60);
    assert(pitch->pitch_at(-1.0f) == 60);
    assert(pitch->pitch_at(1000.0f) == 36);

    const std::vector<ProjectedHitCandidate> candidates{
        {{1}, 10.0f, 10.0f, 30.0f, 30.0f},
        {{2}, 10.0f, 10.0f, 30.0f, 30.0f},
    };
    auto hit = hit_test_projected_items(candidates, 20.0f, 20.0f, 0.0f);
    assert(hit && hit->item.value == 2);
    assert(hit->region == ProjectedHitRegion::Body);
    assert(!hit_test_projected_items(candidates, std::numeric_limits<float>::quiet_NaN(), 20.0f,
                                     0.0f));
    return 0;
}
