# Plug-in editor performance

Guidance for authors of a Vellum editor embedded in a plug-in. The aim is an
editor that opens, draws and responds at least as fast as the same product
built with Pulp's own UI, and uses no more memory: editor open, first content,
main-thread time per input event, frames per interaction, idle frames, peak
RSS and load time.

Each rule below came from a measured regression while moving shipped plug-ins
to Vellum. They are rules for editor code. Where a Vellum host already does
part of the work, the rule names the host and the source that does it; every
other host behaviour is the host's own policy, and an editor should not depend
on it.

## Frames

- **Request repaints; don't paint in the request.** `View::request_repaint()`
  hands the request to the attached host and returns. When the frame is
  drawn, and how requests are combined, is the host's policy, so write the
  editor so it works whatever the host does: never call a host's paint or
  present from an input handler, a parameter listener or a timer.
- **Request from `paint()` only while animating.** Treat a request made during
  a paint as a request for another frame: a view that makes one
  unconditionally can keep its host drawing for as long as it is open.
- **Don't assume a frame clock.** `View::frame_clock()` is null when no
  ancestor has one, and an embedding host may install none. Clock
  subscribers and clock-driven animation then never tick, and nothing reports
  it: an analyser or a menu animation simply freezes.
  (`requestAnimationFrame` asks the host for a frame itself, so it does not
  need a clock.) Subscribe in `on_frame_clock_changed()` when a clock exists and
  something is moving, return `false` from the subscriber once it settles,
  release the subscription when the clock changes or the view goes away
  (check the clock's `liveness_token()` first), and otherwise advance from the
  embedding's idle tick (in Pulp, the editor's `editor_idle()`).
- **Sample processor data on the idle tick.** Meters and analysers read their
  data on the idle tick and request a repaint only when the value moved or a
  decay is still visible. They need no timer of their own. A processor that
  stops publishing while silent should publish one silent frame first, or the
  meter keeps showing the last level.
- **Stop timers when idle.** A timer started by a click should stop on the
  first tick with no work. A stop condition that reads "the frame clock has no
  subscribers" never holds when there is no clock.
- **One frame per resize step.** Record the new size during a live resize and
  paint once at the next frame, rather than resizing the surfaces and painting
  inside each resize call. Open at the final size, so the first presented
  frame is not resized.
- **One relayout per user action.** A host can lay out and paint inside each
  relayout request. Change all the state an action touches, then request once.
- **Invalidate layout when state changes outside input.** Lay-out on request
  is the safe assumption. If a poll, an idle tick or any other non-input path
  changes something that affects layout (a minimum height, a content size, a
  scroll extent), call `invalidate_layout()` and request a repaint, or the old
  layout can stay on screen until the next click.
- **Coalesce drags.** Deliver pointer motion once per frame with the latest
  sample, and write no framework state per sample.

## Input and focus

- **The first click should work.** A press on a control in a window that is
  not key should reach the control, not only bring the window forward. On
  macOS that means the plug-in host view answers YES to `acceptsFirstMouse:`.
- **A knob click shouldn't take the keyboard.** Take first responder only
  while a text field (or a control that navigates by keyboard while open, such
  as an open combo box) is focused, and return the keyboard to the view that
  had it. Taking it on every click steals the DAW's shortcuts. It can also
  cost memory: in one macOS measurement (a CLAP plug-in in an off-screen probe
  host), the first click made AppKit initialize `NSTextInputContext`, loaded
  image count went from 829 to 1264, and resident memory rose by about 24 MB.

## Open, load and memory

- **Prewarm scripts where the embedding supports it.** Compile an editor's
  scripts off the open path, for example when the plug-in loads (Pulp offers
  this through `Processor::editor_prewarm()`). Confirm it with a trace of a
  cold process, where the compile should run on a worker thread before the
  editor opens. Equal open times with and without prewarm prove nothing,
  because a warm cache can hide the difference.
- **Declare the background.** Tell the embedding the colour the editor's root
  paints, so whatever the host shows before the first frame matches it (in
  Pulp, `Processor::editor_background()`). If the colours differ, every open
  can flash.
- **Load UI code at the first open.** Dead-strip, hide inline symbols, export
  a deliberate ABI, and keep the editor's code in an image only an open editor
  loads, so audio-only instances, scans and bounces pay nothing for it.
- **Keep cache keys few.** The canvas paragraph cache is process-wide and
  bounded, and an entry is not tied to the editor that drew it, so entries
  can stay after that editor closes. Its key includes the text and the size,
  so each distinct string at each size can become its own entry, and many
  one-off keys churn the cache. Show readouts at the precision the label
  displays, and change font sizes that scale with the window in steps. Give
  any cache you own a budget.

## Measuring

Compare the Vellum build (B) with the same product's Pulp-UI build (A) on the
same machine and load, in CLAP, AU and VST3, at 1x and 2x. Take two
independent sets of at least 10 runs of A: for each metric, the noise floor is
the absolute difference between their medians. Then take at least 10 runs of
B. B passes a metric when its median is at or below A's median plus that
floor. Pulp's `tools/testing/daw-smoke/reaper_perf_capture.py --recipe
row10-editor-ab` runs a stricter version of this comparison (a permutation
test per metric). The
[parity tools](../tools/parity/README.md) record the host-side observations.

- **Open time ends at the first frame with content**, not when attach returns
  or a background-only frame appears.
- **Count presents and drawable acquisitions inside input handlers.** They
  should be zero; main-thread time per event is the symptom.
- **Fewer frames is not automatically a win.** An idle editor that presents
  less than A may have a frozen analyser or meter. Play audio and check that
  the animated parts move at A's rate.
- **Check which binary loaded.** A DAW can load an installed release instead of
  the bundle you built. Confirm the loaded image path on every run.
- **Compare a trace slice only when both builds emit it.** A slice one stack
  does not emit reads as a free win.
- **Trust counts over times.** Presents, layouts and repaint requests per
  action are stable; wall times on a busy machine are not.
