#include "framework_test.hpp"

#include <vellum/canvas/text_shaper.hpp>

#include <string>

using vellum::canvas::BreakMode;
using vellum::canvas::TextShaper;

namespace {

constexpr float kBox = 200.0f;

// The widest line a layout produced, to compare with the box.
float widest_line(BreakMode mode, const std::string& text) {
    TextShaper shaper;
    const auto prepared = shaper.prepare(text, "system", 14.0f);
    const auto layout = shaper.layout_with_lines(prepared, kBox, 0, 0, mode);
    float widest = 0.0f;
    for (const auto& line : layout.lines)
        widest = widest > line.width ? widest : line.width;
    return widest;
}

} // namespace

// A long token that follows a space is moved to its own line by the soft break
// and must then be sliced there, not left to overflow the box.
FRAMEWORK_TEST(anywhere_splits_an_over_wide_token_after_a_space) {
    const std::string text = "child PATH=" + std::string(300, 'x');
    CHECK(widest_line(BreakMode::anywhere, text) <= kBox + 0.5f);
    CHECK(widest_line(BreakMode::break_word, text) <= kBox + 0.5f);
}

// Control: `normal` keeps the whole token, so the same text does overflow.
// It shows the measurement above can see an over-wide line.
FRAMEWORK_TEST(normal_wrap_still_overflows_the_same_token) {
    const std::string text = "child PATH=" + std::string(300, 'x');
    CHECK(widest_line(BreakMode::normal, text) > kBox + 0.5f);
}

int main() { return framework_test::run_all(); }
