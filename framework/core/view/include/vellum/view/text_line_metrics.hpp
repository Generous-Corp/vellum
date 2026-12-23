// Where captured text lines put their baselines, from the browser-measured
// line metrics (design_line_metrics.hpp).
#pragma once

#include <vellum/view/design_line_metrics.hpp>

#include <optional>

namespace vellum::view {

/// Where the baseline of a captured line sits below the top of its run rect,
/// for a rect `line_height` CSS px tall. `css_descent` is the face's own
/// typographic descent, used only when `measured` is absent.
///
/// Measured font metrics center the run's leading around the baseline.
/// Legacy captures fall back to the rounded descent from the rect bottom.
float captured_baseline_offset(float line_height, float css_descent,
                               const std::optional<LineMetrics>& measured);

/// The baseline of a captured line whose rect top is at `line_top` in the
/// label's coordinates and whose baseline sits `offset` below that top,
/// snapped to a whole CSS px the way Chromium paints it. `root_y` is the
/// label's y offset from the captured frame, the grid the snap is measured
/// on, so an embed offset, scroll or transform outside the frame never moves
/// it. Returns label-local coordinates.
float captured_baseline(float line_top, float offset, float root_y);

} // namespace vellum::view
