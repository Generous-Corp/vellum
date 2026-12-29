#pragma once

#include <vellum/canvas/canvas.hpp>

namespace vellum::view {
class Knob;
class SpriteStrip;
}

// The widget and designed-control painters share captured pointer geometry.
// Read the indicator from the control and keep sprite layout in Knob::paint.

namespace vellum::view {

// Rotating indicator notch, shared by the silver vector knob and the
// single-frame sprite-body knob. Draws a short radial line at the value's
// angle (value 0..1 → [-135°, +135°], the analog-synth convention), centered
// at (cx, cy): a dark backing stroke for contrast plus the bright pointer on
// top. `notch_r` is the extent — the line runs from 35% to 95% of it; the two
// stroke widths scale from `width_ref`.
void draw_knob_indicator_notch(canvas::Canvas& canvas,
                               float cx, float cy,
                               float notch_r, float width_ref,
                               float value);

// A captured dot has identical positive radii in the authored geometry.
bool has_captured_dot(const Knob& knob);

// Scale both radii against the current body, preserving the captured phase,
// outline and color. The caller resolves the width and color for its skin.
void draw_knob_captured_pointer(canvas::Canvas& canvas, const Knob& knob,
                                float cx, float cy, float radius, float width,
                                canvas::Color color, float value);

// Whether the frame at (fx, fy) of a byte-backed sprite strip can be drawn,
// shared by the Knob and Fader strip paints. Bytes that decode are bounded by
// the strip's declared size, which the draw scales the image to; the first
// successful measure is recorded on the strip. Raw RGBA bytes are bounded by
// their byte count.
bool byte_strip_frame_in_bounds(canvas::Canvas& canvas, SpriteStrip& strip, int fx, int fy);

}  // namespace vellum::view
