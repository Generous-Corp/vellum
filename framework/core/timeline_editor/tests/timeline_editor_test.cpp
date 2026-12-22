#include <vellum/timeline_editor/hit_test.hpp>
#include <vellum/timeline_editor/viewport_projection.hpp>

#include <cmath>
#include <iostream>
#include <limits>
#include <vector>

using namespace vellum::timeline;
using namespace vellum::timeline_editor;

#define CHECK(...)                                                                  \
    do {                                                                            \
        if (!(__VA_ARGS__)) {                                                       \
            std::cerr << "check failed: " << #__VA_ARGS__ << '\n';               \
            return 1;                                                               \
        }                                                                           \
    } while (false)

int main() {
    auto time = TickProjection::create({100}, {400}, {20.0f, 800.0f});
    CHECK(time);
    CHECK(std::abs(time->x_at({300}) - 420.0f) < 0.001f);
    CHECK(time->tick_at(20.0f).value == 100);
    CHECK(time->tick_at(820.0f).value == 500);
    CHECK(time->tick_at(-100.0f).value == 100);
    CHECK(!TickProjection::create({0}, {0}, {0.0f, 1.0f}));

    auto extreme_time = TickProjection::create(
        {std::numeric_limits<std::int64_t>::min()},
        {std::numeric_limits<std::int64_t>::max()}, {0.0f, 1.0f});
    CHECK(extreme_time);
    CHECK(std::abs(extreme_time->x_at({std::numeric_limits<std::int64_t>::max()}) - 2.0f) < 0.001f);
    CHECK(extreme_time->tick_at(1.0f).value == -1);

    auto pitch = PitchProjection::create(36, 60, {4.0f, 250.0f});
    CHECK(pitch);
    CHECK(pitch->row_height() > 0.0f);
    CHECK(pitch->pitch_at(pitch->y_at(60)) == 60);
    CHECK(pitch->pitch_at(-1.0f) == 60);
    CHECK(pitch->pitch_at(1000.0f) == 36);

    const std::vector<ProjectedHitCandidate> candidates{
        {{1}, 10.0f, 10.0f, 30.0f, 30.0f},
        {{2}, 10.0f, 10.0f, 30.0f, 30.0f},
    };
    auto hit = hit_test_projected_items(candidates, 20.0f, 20.0f, 0.0f);
    CHECK(hit && hit->item.value == 2);
    CHECK(hit->region == ProjectedHitRegion::Body);
    CHECK(!hit_test_projected_items(candidates, std::numeric_limits<float>::quiet_NaN(), 20.0f,
                                    0.0f));
    return 0;
}
