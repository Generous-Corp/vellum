#pragma once

#include <TargetConditionals.h>
#if TARGET_OS_OSX

#include <vellum/view/geometry.hpp>
#include <vellum/view/view_fwd.hpp>

#import <Cocoa/Cocoa.h>

// Per-binary-unique ObjC class names (renames VellumMirrorView and friends when a
// shipped binary defines PULP_VIEW_OBJC_SUFFIX). Must precede the @interface.
#include "pulp_mac_objc_names.h"

// Shared private interface for the macOS host's NSView implementation.
// Method bodies stay split across focused .mm files to keep the main host
// implementation below the hotspot-size ceiling.
@interface VellumMirrorView : NSView
@property (nonatomic, assign) vellum::view::View* rootView;
@property (nonatomic, assign) vellum::view::FrameClock* frameClock;
// Measured-dt source for the animation timer. Owned by the host; set alongside
// frameClock. Without it the timer would have to invent a dt (it used to
// hardcode 1/60), which desynchronises every animation from wall time.
@property (nonatomic, assign) vellum::view::HostFramePump* framePump;
@property (nonatomic, strong) NSTimer* animationTimer;
@property (nonatomic, strong) NSTrackingArea* trackingArea;
// The CPU view owns root layout directly in setFrameSize:. The Metal subclass
// delegates it to MacGpuWindowHost, which may pin an authored design viewport;
// letting both paths lay out would expose a transient window-sized tree.
@property (nonatomic, assign) BOOL hostOwnsRootLayout;
/// The window's own background, 0xRRGGBB (WindowOptions::background_rgb): the
/// fill under the tree and, for the GPU view, the backing layer's colour
/// shown before the first Metal frame. Defaults to the framework default.
@property (nonatomic, assign) uint32_t backgroundRGB;
// Inverse design-viewport transform applied to every window-space input
// point before hit_test. Set by WindowHost::set_design_viewport; nil
// when no design viewport is in effect (identity).
@property (nonatomic, copy) vellum::view::Point (^pointTransform)(vellum::view::Point);
// pulp #2502 — the host destructor MUST call this before the View tree /
// WidgetBridge / ScriptEngine the deferred-click blocks were built from can
// be freed. It invalidates every still-queued `mouseUp:` deferred-click block
// so none of them can run a `std::function` (`on_click` / `on_global_click`)
// whose closure references freed bridge/engine state.
- (void)prepareForTeardown;
/// The root view for anything that comes from the user, or null when there is
/// none or PluginViewHost::stop_input() was called. Every method that hands
/// input to the views asks it first.
- (vellum::view::View*)inputRoot;
/// Tells a control that is still pressed that its press is over and no release
/// will come. Call it before -prepareForTeardown, which forgets the press.
- (void)cancelHeldPress;
- (void)setRelativeMouseMode:(BOOL)enabled;
/// Opt IN to per-frame drag coalescing. Default NO, and that default is
/// deliberate: a host that does not drive `flushCoalescedPointerInput` every
/// frame would strand held motion forever, so holding is enabled only by a
/// host that has committed to flushing. The GPU host sets this when it starts
/// its display link; the CPU host (no display link) leaves it NO and keeps
/// dispatching each sample immediately, exactly as before.
@property (nonatomic, assign) BOOL coalescePointerInput;

/// Deliver drag motion held since the last presented frame.
///
/// `mouseDragged:` holds motion rather than dispatching it, so the host MUST
/// call this once per presented frame — otherwise held input is never
/// delivered. Call it before the frame's render decision, not after: a frame
/// that decides not to paint must still release input, or latency grows
/// without bound while the UI is visually idle. Safe to call when nothing is
/// held.
- (void)flushCoalescedPointerInput;

/// Re-resolve the cursor at the last known pointer position and push it to
/// AppKit only when it changed.
///
/// AppKit re-asks which cursor to show when the pointer MOVES; it never re-asks
/// because the content under a still pointer changed. A host calls this from
/// its frame path so a layout pass that slides a different view under a
/// stationary pointer updates the cursor immediately instead of at the user's
/// next mouse move or click. No-op when the pointer is outside the view.
- (void)refreshHoverCursor;

/// Bring hover state in line with content that moved under a still pointer:
/// the exits, enters and positioned move a pointer movement would have
/// produced. Call it after layout and before paint, so the frame paints the
/// hover it established. It runs widget and script callbacks, and one of them
/// may tear down the host that owns this view, so a caller must not touch its
/// host afterwards before checking the host is still alive. Returns YES when
/// hover changed. No-op when the pointer is outside the view or over a native
/// child.
- (BOOL)reconcileStationaryHover;
@end

#endif
