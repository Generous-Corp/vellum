#include "framework_test.hpp"

#include <vellum/canvas/text_shaper.hpp>

#include <vellum/canvas/attributed_string.hpp>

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

// A token made of several joined style spans, each narrow enough alone.
float widest_rich_line(BreakMode mode) {
    vellum::canvas::AttributedString text;
    text.append("child ", vellum::canvas::Color::rgba8(0, 0, 0, 255));
    for (int i = 0; i < 8; ++i)
        text.append(std::string(12, 'x'),
                    vellum::canvas::Color::rgba8(i % 2 ? 255 : 0, 0, 0, 255));
    TextShaper shaper;
    const auto prepared = shaper.prepare(text);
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

// The soft break moves several joined style spans to a new line; their sum is
// wider than the box, so the first over-wide run must be sliced there.
FRAMEWORK_TEST(anywhere_splits_a_mixed_style_token_moved_by_a_soft_break) {
    CHECK(widest_rich_line(BreakMode::anywhere) <= kBox + 0.5f);
    CHECK(widest_rich_line(BreakMode::break_word) <= kBox + 0.5f);
}

// Control: normal wrapping keeps the whole token on one line, so the same text does
// overflow and the measurement can see it.
FRAMEWORK_TEST(normal_wrap_overflows_the_same_mixed_style_token) {
    CHECK(widest_rich_line(BreakMode::normal) > kBox + 0.5f);
}

// A line can end with less room than one glyph. The next style span then starts
// a new line; taking one glyph anyway would overflow the box. The box is sized
// from the measured glyph, so the case does not depend on the installed font.
FRAMEWORK_TEST(anywhere_breaks_before_a_span_when_no_glyph_fits) {
    vellum::canvas::AttributedString one;
    one.append(std::string(12, 'x'), vellum::canvas::Color::rgba8(0, 0, 0, 255));
    TextShaper shaper;
    const float span = shaper.prepare(one).total_width();
    const float glyph = span / 12.0f;
    CHECK(glyph > 1.0f);

    vellum::canvas::AttributedString text;
    for (int i = 0; i < 4; ++i)
        text.append(std::string(12, 'x'),
                    vellum::canvas::Color::rgba8(i % 2 ? 255 : 0, 0, 0, 255));
    const auto prepared = shaper.prepare(text);
    for (const auto mode : {BreakMode::anywhere, BreakMode::break_word}) {
        const float box = 2.0f * span + 0.5f * glyph;
        const auto layout = shaper.layout_with_lines(prepared, box, 0, 0, mode);
        CHECK(layout.lines.size() == 2);
        for (const auto& line : layout.lines)
            CHECK(line.width <= box);
    }
}

int main() { return framework_test::run_all(); }
