// Popup placement and focus decisions, compiled directly from
// framework/core/platform/src/popup_window.cpp so every host runs them.

#include "framework_test.hpp"

#include <vellum/platform/popup_window.hpp>

#include <cstring>

namespace {

using namespace vellum::platform;

const PopupRect kScreen{0, 0, 1000, 800};

FRAMEWORK_TEST(dismiss_reasons_have_stable_names) {
    CHECK(std::strcmp(to_string(PopupDismissReason::client), "client") == 0);
    CHECK(std::strcmp(to_string(PopupDismissReason::outside_click), "outside_click") == 0);
    CHECK(std::strcmp(to_string(PopupDismissReason::escape), "escape") == 0);
    CHECK(std::strcmp(to_string(PopupDismissReason::focus_lost), "focus_lost") == 0);
    CHECK(std::strcmp(to_string(PopupDismissReason::parent_closed), "parent_closed") == 0);
}

FRAMEWORK_TEST(a_popup_is_never_narrower_than_its_anchor) {
    const PopupRect frame = place_popup({100, 100, 300, 20}, 120, 50, kScreen, PopupPlacement::below);
    CHECK(frame.width == 300);
    CHECK(frame.x == 100);
}

FRAMEWORK_TEST(below_and_above_sit_against_the_anchor) {
    const PopupRect anchor{100, 300, 80, 20};
    const PopupRect below = place_popup(anchor, 80, 50, kScreen, PopupPlacement::below);
    CHECK(below.y == 320);
    const PopupRect above = place_popup(anchor, 80, 50, kScreen, PopupPlacement::above);
    CHECK(above.y == 250);
}

FRAMEWORK_TEST(the_origin_is_pulled_back_inside_the_visible_area) {
    const PopupRect right = place_popup({950, 100, 40, 20}, 200, 50, kScreen, PopupPlacement::below);
    CHECK(right.x == 800); // right edge at 1000
    const PopupRect left = place_popup({-30, 100, 10, 20}, 100, 50, kScreen, PopupPlacement::below);
    CHECK(left.x == 0);
    const PopupRect bottom = place_popup({100, 790, 80, 10}, 80, 100, kScreen, PopupPlacement::below);
    CHECK(bottom.y == 700);
    const PopupRect top = place_popup({100, 10, 80, 10}, 80, 100, kScreen, PopupPlacement::above);
    CHECK(top.y == 0);
}

FRAMEWORK_TEST(auto_flip_takes_the_side_that_fits_else_the_roomier_one) {
    // Room below: stays below.
    CHECK(place_popup({100, 100, 80, 20}, 80, 200, kScreen, PopupPlacement::auto_flip).y == 120);
    // Not enough below, enough above: flips above.
    CHECK(place_popup({100, 700, 80, 20}, 80, 200, kScreen, PopupPlacement::auto_flip).y == 500);
    // Neither fits: the side with more room wins, then the frame is pulled on-screen.
    const PopupRect tall = place_popup({100, 500, 80, 20}, 80, 600, kScreen, PopupPlacement::auto_flip);
    CHECK(tall.y == 0); // above has 500 against 280 below: y = -100, pinned to the top
}

FRAMEWORK_TEST(an_oversized_popup_keeps_its_size_and_is_pinned_to_the_top_left) {
    const PopupRect frame = place_popup({100, 100, 80, 20}, 1500, 1200, kScreen, PopupPlacement::below);
    CHECK(frame.width == 1500);
    CHECK(frame.height == 1200);
    CHECK(frame.x == 0);
    CHECK(frame.y == 0); // extends past the right and bottom edges
}

FRAMEWORK_TEST(pixel_placement_preserves_a_second_monitor_origin_at_150_percent) {
    const PopupRect work{1920, -200, 2560, 1440};
    // The parent supplies physical anchor pixels; only the popup size is scaled.
    const auto frame = place_popup({2200, 100, 120, 30}, 200 * 1.5f, 100 * 1.5f,
                                   work, PopupPlacement::below);
    CHECK(frame.x == 2200 && frame.y == 130);
    CHECK(frame.width == 300 && frame.height == 150);
    const auto edge = place_popup({4400, 1200, 80, 30}, 300, 150, work,
                                  PopupPlacement::auto_flip);
    CHECK(edge.x == 4180 && edge.y == 1050);
}

FRAMEWORK_TEST(resigning_key_decisions) {
    CHECK(popup_resign_action(true, false, 0) == PopupResignAction::stay_open);
    CHECK(popup_resign_action(true, true, 99) == PopupResignAction::stay_open);
    CHECK(popup_resign_action(false, true, 0) == PopupResignAction::take_key_back);
    CHECK(popup_resign_action(false, true, 2) == PopupResignAction::take_key_back);
    // Bounded: a window that keeps handing key back and forth cannot keep the popup alive.
    CHECK(popup_resign_action(false, true, 3) == PopupResignAction::close_focus_lost);
    CHECK(popup_resign_action(false, false, 0) == PopupResignAction::close_focus_lost);
}

} // namespace

int main() {
    return framework_test::run_all();
}
