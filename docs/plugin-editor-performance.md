# Plug-in editor performance

A Vellum editor embedded in a plug-in should open, draw and respond at least as
fast as the same product built with Pulp's own UI, and use no more memory:
editor open, first content, main-thread time per input event, frames per
interaction, idle frames, peak RSS and load time. These rules keep it there.
Each one was found as a measured regression while moving shipped plug-ins to
Vellum.

## Frames

- **Request repaints; don't paint in the request.** `View::request_repaint()`
  marks the editor dirty and returns. For an ordinary request the host
  presents at its next frame, at most once per refresh, and only when
  something is dirty. The host's own synchronous presents (a content-first
  open, a resize before its first refresh) and continuous-repaint mode are
  exceptions, not patterns to copy. Never call a host's paint or present from
  an input handler, a parameter listener or a timer.
- **Request from `paint()` only while animating.** A request made during a
  paint asks for the next frame, so a view that does it unconditionally draws
  every refresh forever.
- **Don't assume a frame clock.** `View::frame_clock()` is null when no ancestor
  has one, and an embedding host may install none. Clock subscribers,
  `requestAnimationFrame` and clock-driven animation then never tick, and
  nothing reports it: an analyser or a menu animation simply freezes.
  Subscribe in `on_frame_clock_changed()` when a clock exists and something
  is moving, return `false` from the subscriber once it settles, release the
  subscription when the clock changes or the view goes away (check the
  clock's `liveness_token()` first), and otherwise advance from the
  embedding's idle tick (in Pulp, the editor's `editor_idle()`).
- **Sample processor data on the idle tick.** Meters and analysers read their
  data on the idle tick and request a repaint only when the value moved or a
  decay is still visible. They need no timer of their own. A processor that
  stops publishing while silent publishes one silent frame first, or the
  meter keeps showing the last level.
- **Stop timers when idle.** A timer started by a click stops on the first tick
  with no work. A stop condition that reads "the frame clock has no
  subscribers" never holds when there is no clock.
- **One frame per resize step.** A live resize records the new size; the next
  refresh resizes the surfaces and paints once. Open at the final size, so the
  first presented frame is not resized.
- **One relayout per user action.** A host can lay out and paint inside each
  relayout request. Change all the state an action touches, then request once.
- **Invalidate layout when state changes outside input.** A plug-in host lays
  out only when layout is invalidated. If a poll, an idle tick or any other
  non-input path changes something that affects layout (a minimum height, a
  content size, a scroll extent), call `invalidate_layout()` and request a
  repaint, or the old layout stays on screen until the next click.
- **Coalesce drags.** Deliver pointer motion once per refresh with the latest
  sample, and write no framework state per sample.

## Input and focus

- **The first click works.** A press on a control in a window that is not key
  must reach the control, not only bring the window forward, so a plug-in
  host view answers YES to `acceptsFirstMouse:`.
- **A knob click doesn't take the keyboard.** A plug-in host view takes first
  responder only while a text field (or a keyboard-navigable view) is focused,
  and returns the keyboard to the view that had it. Taking it on every click
  steals the DAW's shortcuts. On macOS any first-responder change also makes
  AppKit initialize `NSTextInputContext`, which loads several hundred system
  frameworks: about 24 MB resident on the first click in a host that had not
  loaded them.

## Open, load and memory

- **Prewarm scripts.** A scripted editor hands its scripts to the prewarm
  worker when the plug-in loads, so parsing is off the open path. Check it in
  a trace of a cold process: the prewarm work runs on a worker thread before
  the editor opens. Equal open times with prewarm disabled are inconclusive,
  because a warm cache can hide the difference.
- **Declare the background.** The host fills the layer with the editor's
  declared background before the first frame. If the root paints another
  colour, every open flashes.
- **Load UI code at the first open.** Dead-strip, hide inline symbols, export a
  deliberate ABI, and keep the editor's code in an image only an open editor
  loads, so audio-only instances, scans and bounces pay nothing for it.
- **Keep cache keys few.** The paragraph cache is process-wide and keeps its
  entries after the editor closes; each distinct string at each size is one
  entry. Show readouts at the precision the label displays, and change font
  sizes that scale with the window in steps. Give any cache you own a budget.

## Measuring

Compare the Vellum build (B) with the same product's Pulp-UI build (A) on the
same machine and load, in CLAP, AU and VST3, at 1x and 2x. Run A against A
first: B passes when it is at or below A plus that noise floor. The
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
