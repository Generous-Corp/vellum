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
- **Request from `paint()` only while animating.** A view that requests a
  repaint from every paint can keep its host drawing for as long as it is
  open.
- **Don't assume a frame clock.** `View::frame_clock()` is null when no
  ancestor has one, and an embedding host may install none. Clock
  subscribers and clock-driven animation then never tick, and nothing reports
  it: an analyser or a menu animation simply freezes.
  (`requestAnimationFrame` asks the host for a frame without a clock, but its
  callbacks run only when the host calls
  `WidgetBridge::service_frame_callbacks()`; check that the host you ship
  does.) Subscribe in `on_frame_clock_changed()` when a clock exists and
  something is moving, return `false` from the subscriber once it settles,
  release the subscription when the clock changes or the view goes away
  (check the clock's `liveness_token()` first), and otherwise advance from the
  host's idle callback (`PluginViewHost::set_idle_callback`), forwarded to
  the views that animate.
- **Sample processor data on the idle tick.** Meters and analysers read their
  data on the idle tick and request a repaint only when the value moved or a
  decay is still visible. They need no timer of their own. A processor that
  stops publishing while silent should publish one silent frame first, or the
  meter keeps showing the last level.
- **Stop timers when idle.** A timer started by a click should stop on the
  first tick with no work. A stop condition that reads "the frame clock has no
  subscribers" never holds when there is no clock.
- **Keep resize steps cheap.** During a live resize, editor code should only
  record the new size and lay out; never paint, present or rebuild resources
  per step. How often the surface is repainted while resizing is the host's
  part. Measure the shipping host's `set_size()` path and count presents; do
  not assume that a call paints before it returns or that one present per step
  is available to editor code. Open at the final size, so the first presented
  frame is not resized.
- **One relayout per user action.** A host can lay out and paint inside each
  relayout request. Change all the state an action touches, then request once.
- **Invalidate layout when state changes outside input.** Lay-out on request
  is the safe assumption. If a poll, an idle tick or any other non-input path
  changes something that affects layout (a minimum height, a content size, a
  scroll extent), call `invalidate_layout()` and request a repaint, or the old
  layout can stay on screen.
- **Coalesce drags.** Deliver pointer motion once per frame with the latest
  sample, and write no framework state per sample.

## Input and focus

- **Measure the first click.** Whether a press on a control in an inactive
  window reaches the control or only brings the window forward is host policy.
  On macOS, inspect the host view's `acceptsFirstMouse:` implementation and
  measure the behavior of the host you ship on; editor code cannot change that
  policy.
- **A knob click shouldn't take the keyboard.** Take first responder only
  while a text field (or a control that navigates by keyboard while open, such
  as an open combo box) is focused, and return the keyboard to the view that
  had it. Taking it on every click steals the DAW's shortcuts. On macOS it can
  also cost memory: a first-responder change can make AppKit initialize
  `NSTextInputContext` and load several hundred system frameworks that the
  host had not loaded.

## Open, load and memory

These depend on what the embedding provides. Treat each as a check to make on
your own host: use the hook where one exists, and measure the result.

- **Prewarm scripts where the embedding supports it.** Compile an editor's
  scripts off the open path, for example when the plug-in loads, using the
  embedding's prewarm hook if it has one. Confirm it with a trace of a
  cold process, where the compile should run on a worker thread before the
  editor opens. Equal open times with and without prewarm prove nothing,
  because a warm cache can hide the difference.
- **Declare the background.** Tell the embedding the colour the editor's root
  paints, so whatever the host shows before the first frame matches it. If
  the colours differ, every open can flash.
- **Load UI code at the first open.** Dead-strip, hide inline symbols, export
  a deliberate ABI, and keep the editor's code in an image only an open editor
  loads, so audio-only instances, scans and bounces pay nothing for it.
- **Keep cache keys few.** The canvas paragraph cache is process-wide and
  bounded. Entries may survive an editor close and leave through eviction, a
  font registration or an explicit `clear()`; verify the teardown behavior of
  the host you ship on before relying on either retention or clearing. Its key
  includes the text and the size, so each distinct string at each size can
  become its own entry, and many one-off keys churn the cache. Show readouts at
  the precision the label displays, and change font sizes that scale with the
  window in steps. Give any cache you own a budget.

## Measuring

Compare the Vellum build (B) with the same product's Pulp-UI build (A) on the
same machine and load, in CLAP, AU and VST3, at 1x and 2x. In one session,
run three sets in rotation (A1, A2, B, A1, A2, B, ...) until each has at least
10 runs, after one discarded warm-up run of each build. Keep every other run;
a run that crashed or never opened the editor fails the comparison rather than
being dropped. For each metric, the comparison tolerance is the absolute
difference between the medians of A1 and A2. It can be zero while single runs
vary widely, so report each set's spread (minimum to maximum) next to it and
treat a difference inside that spread as noise. For a lower-is-better metric
(editor open, first content, main-thread time per event, presents per
interaction, peak RSS, load time), B passes when its median is at or below the
median of A1 and A2 together plus that tolerance. Frame counts while something animates are not
lower-is-better: there B passes only when every animated part changes at least
at A's rate with live audio, because fewer frames can mean a frozen animation.
The
[parity tools](../tools/parity/README.md) record the host-side observations.

- **Open time ends at the first frame with content**, not when attach returns
  or a background-only frame appears.
- **Count presents and drawable acquisitions inside input handlers.** They
  should be zero; main-thread time per event is the symptom.
- **Fewer frames is not automatically a win.** An idle editor that presents
  less than A may have a frozen analyser or meter. Play audio and check that
  the animated parts move at A's rate.
- **Check idle presents separately.** During a settled window with no input,
  measure presents for the same duration in A and B. B passes the idle-frame
  check when it presents no more often than A plus the measured A/A tolerance
  and still reports the same settled visual state.
- **Check which binary loaded.** A DAW can load an installed release instead of
  the bundle you built. Confirm the loaded image path on every run.
- **Compare a trace slice only when both builds emit it.** A slice one stack
  does not emit reads as a free win.
- **Trust counts over times.** Presents, layouts and repaint requests per
  action are stable; wall times on a busy machine are not.
