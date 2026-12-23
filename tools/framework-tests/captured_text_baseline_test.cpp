#include "framework_test.hpp"

#include <vellum/view/text_line_metrics.hpp>

FRAMEWORK_TEST(measured_text_leading_is_split_across_the_baseline) {
    using vellum::view::captured_baseline_offset;
    const vellum::view::LineMetrics arial{14.0f, 3.0f};
    CHECK(captured_baseline_offset(18.0f, 99.0f, arial) == 14.5f);
    CHECK(captured_baseline_offset(17.0f, 99.0f, arial) == 14.0f);
    CHECK(captured_baseline_offset(16.0f, 99.0f, arial) == 13.5f);
}

FRAMEWORK_TEST(legacy_captures_keep_the_rounded_descent_and_frame_grid) {
    using namespace vellum::view;
    CHECK(captured_baseline_offset(20.0f, 4.117f, std::nullopt) == 16.0f);
    CHECK(captured_baseline(2.25f, 13.0f, 10.375f) == 15.625f);
}

int main() { return framework_test::run_all(); }
