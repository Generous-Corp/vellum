// The platform-free arithmetic behind native window hosts: click counting and
// the conversion between physical pixels and logical units.

#include "framework_test.hpp"

#include <vellum/render/gpu_loss.hpp>
#include <vellum/view/click_counter.hpp>
#include <vellum/view/host_window_scale.hpp>

#include <cmath>
#include <cstdint>

using namespace vellum::view;

namespace {

constexpr ClickCounter::Limits kLimits{500, 2, 2};

FRAMEWORK_TEST(presses_close_in_time_and_place_count_up) {
    ClickCounter clicks;
    CHECK(clicks.press(MouseButton::left, 1000, 10, 10, kLimits) == 1);
    CHECK(clicks.press(MouseButton::left, 1500, 12, 8, kLimits) == 2);
    CHECK(clicks.press(MouseButton::left, 1600, 12, 8, kLimits) == 3);
}

FRAMEWORK_TEST(a_late_distant_or_different_press_starts_again) {
    for (int changed = 0; changed < 4; ++changed) {
        ClickCounter clicks;
        CHECK(clicks.press(MouseButton::left, 1000, 10, 10, kLimits) == 1);
        const auto button = changed == 0 ? MouseButton::right : MouseButton::left;
        const std::uint32_t time = changed == 1 ? 1501 : 1100;
        const int x = changed == 2 ? 13 : 10;
        const int y = changed == 3 ? 7 : 10;
        CHECK(clicks.press(button, time, x, y, kLimits) == 1);
        CHECK(clicks.press(button, time + 10, x, y, kLimits) == 2);
    }
}

FRAMEWORK_TEST(a_reset_starts_the_count_again) {
    ClickCounter clicks;
    clicks.press(MouseButton::left, 1000, 10, 10, kLimits);
    clicks.reset();
    CHECK(clicks.press(MouseButton::left, 1001, 10, 10, kLimits) == 1);
}

FRAMEWORK_TEST(the_click_count_survives_a_wrapping_clock) {
    ClickCounter clicks;
    CHECK(clicks.press(MouseButton::left, 0xFFFFFF00u, 5, 5, kLimits) == 1);
    CHECK(clicks.press(MouseButton::left, 0x00000010u, 5, 5, kLimits) == 2);
    // An older time is not a double click.
    CHECK(clicks.press(MouseButton::left, 0xFFFFFFF0u, 5, 5, kLimits) == 1);
}

FRAMEWORK_TEST(a_logical_size_becomes_physical_pixels) {
    HostWindowScale window(400, 300, 1.0f);
    CHECK(window.native_width() == 400);
    CHECK(window.native_height() == 300);
    CHECK(window.set_scale(1.5f));
    CHECK(window.width() == 400);
    CHECK(window.height() == 300);
    CHECK(window.native_width() == 600);
    CHECK(window.native_height() == 450);
    window.set_logical_size(333, 1);
    CHECK(window.native_width() == 500);
    CHECK(window.native_height() == 2);
}

FRAMEWORK_TEST(a_scale_that_changes_nothing_or_makes_no_sense_is_refused) {
    HostWindowScale window(400, 300, 1.5f);
    for (const float scale : {1.5f, 0.0f, -2.0f, NAN, INFINITY}) CHECK(!window.set_scale(scale));
    CHECK(window.scale() == 1.5f);
    CHECK(window.native_width() == 600);
}

FRAMEWORK_TEST(a_native_size_keeps_its_last_pixel) {
    HostWindowScale window(667, 400, 1.5f);
    // 667 at 1.5x rounds to 1001; both 1000 and 1001 pixels are 667 units.
    CHECK(window.native_width() == 1001);
    const auto pixel_only = window.note_native_size(1000, 600);
    CHECK(pixel_only.native);
    CHECK(!pixel_only.logical);
    CHECK(window.width() == 667);
    CHECK(window.native_width() == 1000);
    CHECK(window.exact_width() * window.scale() == 1000.0f);

    const auto resized = window.note_native_size(1200, 600);
    CHECK(resized.native && resized.logical);
    CHECK(window.width() == 800);
    CHECK(window.height() == 400);
}

FRAMEWORK_TEST(an_echo_or_an_empty_native_size_changes_nothing) {
    HostWindowScale window(400, 300, 1.25f);
    for (const auto& change : {window.note_native_size(500, 375), window.note_native_size(0, 0),
                               window.note_native_size(0, 375)}) {
        CHECK(!change.native);
        CHECK(!change.logical);
    }
    CHECK(window.width() == 400);
    CHECK(window.native_width() == 500);
}

FRAMEWORK_TEST(a_requested_size_survives_the_round_trip_at_any_scale) {
    for (const float scale : {0.5f, 0.75f, 1.0f, 1.1f, 1.25f, 1.5f, 1.75f, 2.0f, 3.0f}) {
        for (std::uint32_t size = 1; size <= 1200; ++size) {
            HostWindowScale window(size, size, scale);
            window.note_native_size(window.native_width(), window.native_height());
            if (window.width() != size) {
                CHECK(window.width() == size);
                return;
            }
        }
    }
}

FRAMEWORK_TEST(a_native_position_becomes_logical_and_keeps_its_sign) {
    const HostWindowScale window(400, 300, 1.5f);
    const Point inside = window.to_logical(150, 75);
    CHECK(inside.x == 100.0f && inside.y == 50.0f);
    const Point outside = window.to_logical(-30, -3);
    CHECK(outside.x == -20.0f && outside.y == -2.0f);
}

FRAMEWORK_TEST(a_gpu_is_given_up_after_three_losses_in_a_row) {
    vellum::render::GpuLossRecovery loss;
    for (int round = 0; round < 2; ++round) {
        for (unsigned i = 0; i < loss.max_restarts; ++i) {
            CHECK(loss.may_restart());
            for (unsigned frame = 1; frame < loss.frames_to_trust; ++frame) loss.frame_shown();
        }
        CHECK(!loss.may_restart());
        loss.reset();
    }
    for (unsigned i = 0; i < 2 * loss.max_restarts; ++i) {
        CHECK(loss.may_restart());
        for (unsigned frame = 0; frame < loss.frames_to_trust; ++frame) loss.frame_shown();
    }
}

}  // namespace

int main() {
    return framework_test::run_all();
}
