// Baseline placement for text drawn from a browser-captured line layout.
#include <vellum/view/text_line_metrics.hpp>

#include <cmath>

namespace vellum::view {

float captured_baseline_offset(float line_height, float css_descent,
                               const std::optional<LineMetrics>& measured) {
    // Split the captured rect's extra leading around the browser's font
    // metrics. Putting it all above the baseline shifts odd-height runs.
    if (measured)
        return (line_height + measured->ascent - measured->descent) * 0.5f;
    return line_height - std::round(css_descent);
}

float captured_baseline(float line_top, float offset, float root_y) {
    return std::floor(root_y + line_top + offset + 0.5f) - root_y;
}

} // namespace vellum::view
