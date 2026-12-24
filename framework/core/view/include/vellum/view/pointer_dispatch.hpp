#pragma once

// Platform-agnostic pointer routing shared by the window hosts.
//
// The coordinate walk and the context-menu lookup used to live inside the macOS
// hosts, which meant they could only be exercised by running a real NSView. They
// are pure view-tree logic, so they live here and each platform host calls in.

// Re-exported, not used here: this is an installed public header, and a
// consumer reaching the overlay-dismissal verbs through it keeps compiling.
// IWYU pragma: export
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/view.hpp>

#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>

namespace vellum::view {

/// Convert `root_pos` (root-local, i.e. window space) into `target`'s
/// local-pre-scale coordinates, peeling off the root's scale plus each
/// descendant's bounds offset, `set_scale` transform, and ScrollView scroll
/// offset along the way.
/// `target` must be `root` or a descendant of it.
Point point_to_local(Point root_pos, View* target, View* root);

/// Enter rich + JS pointer delivery from a platform host. The target receives
/// `on_mouse_event` once, the deepest registered View receives the sole full
/// DOM dispatch, and registered ancestors receive only their low-level callback
/// so the JavaScript bubble walk is never re-entered.
void dispatch_dom_pointer_event(View& root, View* target,
                                const MouseEvent& event, bool moving,
                                bool bubble = true);

/// Route a right-click at `root_pos` to the view under it. Returns true when a
/// view had an `on_context_menu` handler and it was invoked.
///
/// The callback BUBBLES: the walk runs from the hit view up to `root` and the
/// nearest listener wins, matching the DOM and matching every other pointer
/// verb here. Real pages depend on it — the handler is routinely on a wrapper
/// while the ink on top is a child canvas or an absolutely-positioned overlay
/// with no listener of its own.
bool dispatch_context_menu(View& root, Point root_pos);

/// Route a context menu to an already-resolved pointer target. Platform hosts
/// that perform overlay-aware hit testing must use this overload so the
/// context-menu channel cannot fall through to a sibling beneath the overlay.
bool dispatch_context_menu(View& root, View* target, Point root_pos);

/// Feed one pointer event to `root`'s gesture arbiter and report whether the
/// host must now YIELD — i.e. whether a recognizer actually took the pointer,
/// so the host skips its own delivery for this event.
///
/// This is the whole gesture-vs-delivery gating decision, in one place. Every
/// host phase (press / drag / release) calls it and early-returns on true.
///
/// The distinction it encodes is the one that is easy to get wrong:
/// `View::dispatch_gesture_pointer_event` returns whether the event was
/// CONSUMED, which is true whenever a recognizer merely EXISTS anywhere on the
/// hit chain — candidates are never pruned mid-session. Only
/// `View::gesture_claimed_pointer` reports an actual claim. A host that yields
/// on the consumed flag makes any control carrying a recognizer permanently
/// undraggable: normal delivery never runs, so the widget sees no press, no
/// drag and no release while looking perfectly alive. Both macOS hosts had
/// that bug; each was fixed separately, and the standalone one was missed,
/// which is why the decision now lives here instead of being spelled out at
/// six call sites.
///
/// Always dispatches, including when it returns false. The arbiter has to see
/// every event to advance its session, so this is NOT a predicate a caller may
/// skip — the return value gates DELIVERY, never the dispatch itself.
bool should_yield_to_gesture(View& root, const MouseEvent& event);

/// Apply the host-side gesture gate and close an already-delivered press when
/// a recognizer claims after that press. Returns true when the caller must skip
/// normal pointer delivery for this event.
///
/// `drag_target` is cleared BEFORE the release callbacks run so an exception or
/// re-entrant message cannot retry the raw drag. A claim on the initial press
/// has no bracket to close; the target is simply cleared. Non-left buttons do
/// not participate in the gesture arbiter and always return false.
bool yield_to_gesture_with_handoff(View& root, View*& drag_target,
                                   const MouseEvent& event,
                                   int click_count = 1);

/// Move input focus within one hosted root while tolerating callbacks that
/// synchronously unmount either the previous or requested focus target.
/// Returns true when non-null `target` remains live after the focus protocol.
/// A null target explicitly blurs this root and returns false. A live
/// non-focusable target is still a valid pointer target; it simply clears any
/// previous focus in this root. The root-owned interaction slot is the source
/// of truth; the process-global focus shim is never consulted.
bool transfer_input_focus(View& root, View* target);

bool transfer_input_focus(View& root, View* target, FocusCause cause);

/// Return this root's live focused input. Uses RootInteractionState rather than
/// the process-global compatibility shim.
View* focused_input_under_root(View& root);

/// Device identity of the pointer a delivery verb is dispatching, stamped onto
/// every MouseEvent the verb builds (including the ancestor-bubble copies).
///
/// Kept as a struct for the same reason WheelHost / MouseDownHost / MouseUpHost
/// are: press and release carried no device fields at all, so a touch could be
/// described on a drag tick but never on the press a widget latches on, and
/// adding `pointer_id` — plus stylus tilt later — would otherwise cost one more
/// positional overload per verb. The drag verb keeps its older
/// `PointerType` + `float` scalar overloads because they are already exported;
/// this struct is the form that also carries `pointer_id`.
struct PointerAttributes {
    PointerType type = PointerType::mouse;
    float pressure = 0.5f;  ///< 0.0-1.0; 0.5 is the mouse default.
    /// 0 = primary pointer, >0 = an additional simultaneous touch. The gesture
    /// arbiter keys its per-pointer sessions on this, and PinchRecognizer /
    /// RotateRecognizer key their touch maps on it, so two touches that share an
    /// id collapse into one and no multi-touch gesture can ever form.
    int pointer_id = 0;
    float altitude_angle = 0.0f;  ///< Stylus altitude above the display plane.
    float azimuth_angle = 0.0f;   ///< Stylus direction around the display plane.
    float movement_x = 0.0f;     ///< Host-reported X delta since the prior event.
    float movement_y = 0.0f;     ///< Host-reported Y delta since the prior event.
    bool has_movement_delta = false;  ///< The host supplied the movement fields.
};

/// Deliver one drag tick of an in-flight gesture to the captured `target`.
///
/// ── Delivery contract (asserted by test_pointer_delivery.cpp) ─────────────
/// The target receives, in this order, EXACTLY ONCE each:
///   1. the MODERN channel — `on_mouse_event(MouseEvent)` with
///      `phase == MousePhase::drag`, carrying `modifiers`, `click_count`,
///      `pointer_type`, `pressure`, and host-reported movement deltas;
///   2. the LEGACY channel — `on_mouse_drag(Point)` then `on_drag(Point)`,
///      which carry a bare local Point and are kept for compatibility;
///   3. ancestor bubbling — `on_drag` on each ancestor that declares one,
///      re-localized to that ancestor.
///
/// Modern-before-legacy is the documented order across every phase, so a widget
/// that latches modifiers in `on_mouse_event` has them in hand before its legacy
/// handler runs. Before this existed the hosts delivered a drag on the legacy
/// channel ONLY, so a view could read modifiers on press and on release but not
/// DURING a drag — making "hold Shift to fine-adjust", the most common plug-in
/// knob idiom, inexpressible.
///
/// `root_pt` is in root-view space; each channel is handed the point localized
/// to its own receiver. No-op when `target` is null or no longer in the tree.
void deliver_mouse_drag(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count = 1,
                        PointerType pointer_type = PointerType::mouse,
                        float pressure = 0.5f);

/// Button-aware overload. The original signature above remains exported so
/// existing SDK clients keep their binary-compatible left-button symbol.
void deliver_mouse_drag(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count,
                        PointerType pointer_type, float pressure,
                        MouseButton button);

/// Attribute-carrying overload — the only drag form that also carries
/// `pointer_id`. Both scalar signatures above remain exported.
void deliver_mouse_drag(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count,
                        MouseButton button, const PointerAttributes& pointer);

/// Offer a key event to `target`, honoring the disabled-input contract
/// documented on `View::set_enabled`: a view that is disabled, or sits inside a
/// disabled ancestor, is not offered the key and the call returns false (not
/// handled). Otherwise returns what `on_key_event` returned. Hosts and routers
/// call this instead of `on_key_event` directly.
bool deliver_key_event(View& target, const KeyEvent& event);

/// Offer committed text (keyboard or IME) to `target` under the same
/// disabled-input contract. Returns true when the text was delivered.
bool deliver_text_input(View& target, const TextInputEvent& event);

/// Report that the set of held modifier keys changed. Call it from the
/// platform's modifier notification (macOS flagsChanged, a Windows modifier
/// virtual-key press or release, X11 or Wayland modifier key events, a DOM
/// `keydown`/`keyup` of a modifier key) with the full set now held.
///
/// The change reaches `View::on_modifier_keys_changed` on the view holding
/// input focus and on every view a pointer press is currently captured by,
/// each at most once, skipping disabled views. A drag therefore sees Shift go
/// down or up mid-drag with no pointer movement. Returns true when at least
/// one view was notified. The call does not de-duplicate; a host should not
/// report key auto-repeat as a change.
bool deliver_modifier_keys_changed(View& root, Modifiers modifiers);

/// Deliver one BUTTONLESS pointer move — a hover — to the view under
/// `root_pt`, which is in root-view space.
///
/// ── Delivery contract (asserted by test_pointer_delivery.cpp) ─────────────
/// In this order:
///   1. hover STATE — `View::simulate_hover`, which raises `set_hovered` along
///      the path to the hit view, clears it everywhere else, and hands the hit
///      view a positioned `on_hover_move`;
///   2. the MODERN channel — `on_mouse_event(MouseEvent)` with
///      `phase == MousePhase::hover`, `is_down == false` and
///      `button == MouseButton::none`;
///   3. the JS channel — `on_dom_pointer_move_event` along the same
///      target-to-root path a drag walks, which is what makes a scripted UI's
///      `pointermove` / `mousemove` listener run.
///
/// Step 3 is the whole reason this verb exists. Hover was the ONLY phase with
/// no portable delivery function, so every native host open-coded it as a bare
/// `simulate_hover` — and `simulate_hover` runs no JavaScript. A scripted UI
/// therefore received `pointerdown`, `pointermove`-while-dragging and
/// `pointerup`, but never a plain hover, so a handler that picks the cursor
/// (`grab` / `col-resize` / `crosshair`) from the pointer position only ever
/// ran once a button went down. That is the shape of the defect a user reports
/// as "the cursor only changes when I click".
///
/// Resolve the cursor AFTER calling this, never before: the value a scripted UI
/// wants published is the one its handler just set.
void deliver_hover_move(View& root, Point root_pt, uint16_t modifiers = 0);

/// Attribute-carrying hover overload, for a host that knows the pointer device
/// (a trackpad/stylus hover) or reports movement deltas.
void deliver_hover_move(View& root, Point root_pt, uint16_t modifiers,
                        const PointerAttributes& pointer);

/// Bring hover state back in line with what is on screen after a frame in
/// which content may have moved under a pointer that did not.
///
/// Scrolling, an animation, a layout change or a list reorder can slide a
/// different view under a stationary pointer, and no pointer event arrives to
/// say so. Call this once per frame after layout has completed and before
/// paint, so the frame paints the hover state it established. It hit-tests the
/// pointer's last position once and:
///   - if the hit view or any view on its path to the root changed (a view
///     reparented under the pointer counts), runs the full hover pass
///     (`deliver_hover_move`): exits, enters, the positioned move and the
///     script pointermove. The move carries the hovering pointer's type and
///     id, the newest modifiers, and no movement delta;
///   - if the path is unchanged but the pointer's position inside the hit view
///     moved (the view moved), delivers a positioned `on_hover_move` only;
///   - otherwise does nothing.
/// It does nothing while any button of the hovering pointer is held, before
/// any pointer event, and after the pointer has left the surface. After a drag
/// it works from the release point.
///
/// It runs hover callbacks, so a host calls it where no other handler is on
/// the stack: a host that paints synchronously when asked to repaint (a
/// plug-in editor) must queue it rather than call it from inside the frame.
/// Returns true when anything was delivered.
bool reevaluate_stationary_hover(View& root);

/// One host frame's stationary-hover step, for a frame loop that paints only
/// when a repaint is owed: settles hover (`reevaluate_stationary_hover`) and
/// returns whether the frame now owes a repaint, which is `needs_repaint` or
/// a hover change. A hover change alters what the frame paints, so a host that
/// dropped it would leave the new hover state unpainted.
[[nodiscard]] bool settle_stationary_hover_for_frame(View& root, bool needs_repaint);

/// One mouse motion for a host that keeps which buttons are physically held
/// apart from which view a press captured. With a captured view it is a drag
/// on `capture_button`. With a button held but nothing captured (a press an
/// overlay consumed, one that hit nothing, one a context menu took) it only
/// records where the pointer is: it is no hover, and the press record stays,
/// so no stationary hover runs until the release. With no button held it is a
/// hover move.
void deliver_host_pointer_motion(View& root, Point root_pt, uint16_t modifiers,
                                 View* capture, MouseButton capture_button,
                                 int click_count, bool button_held);

/// A host ends its captured press without a release: a gesture recognizer
/// sees the cancel, and `capture` (when still in the tree) gets
/// `deliver_mouse_cancel`. `buttons_lost` says whether the buttons are still
/// known to be down:
///   - false (the press was refused, but the button is still held): the
///     button keeps its press record, so no stationary hover runs until its
///     release;
///   - true (focus went elsewhere, so the releases may never arrive): every
///     button of the pointer counts as up, all its press records end, and
///     stationary hover can resume. The host forgets its held buttons too.
void cancel_host_press(View& root, Point root_pt, uint16_t modifiers, View* capture,
                       MouseButton capture_button, int click_count, bool buttons_lost);

/// Press, motion, release and cancel routing for one mouse pointer, for a
/// window host with no platform routing of its own. The host converts its
/// platform events to root coordinates and calls these; the session owns which
/// buttons are physically held, which view a press captured and which button
/// holds that capture. The host keeps only its platform work: capturing the
/// platform pointer while `press` reports a capture, and scheduling repaints.
///
/// A press is routed, in order, to an open dropdown under it, to an open
/// overlay (which may consume it), to a gesture recognizer that claims it, to
/// a context menu for the right button, or to the view under it. Whatever it
/// reaches, its button counts as held from the press until that button's
/// release, a motion whose button state shows it up, or a cancel with the
/// buttons lost, so no stationary hover runs meanwhile.
class HostPointerSession {
public:
    explicit HostPointerSession(View& root)
        : root_(&root), root_alive_(root.import_binding_lifetime_token()) {}
    ~HostPointerSession();
    HostPointerSession(const HostPointerSession&) = delete;
    HostPointerSession& operator=(const HostPointerSession&) = delete;

    /// Destroying the session ends every press record it opened on its root
    /// and has not ended, while that root is alive.
    ///
    /// Cleared when the session is destroyed. Every routing call below runs
    /// widget, script and recognizer callbacks, and one may destroy the host
    /// that owns this session. A host copies this token before a call and,
    /// when the call returns with it cleared, touches nothing of its own: the
    /// session already stopped without touching itself.
    std::shared_ptr<const std::atomic<bool>> alive_token() const noexcept { return alive_; }

    /// The bit `button` has in a held-buttons mask; 0 for `none`.
    static std::uint8_t button_bit(MouseButton button) noexcept;

    /// A button went down at `root_pt`. Returns true when the host should
    /// capture the platform pointer: a view captured the press, or a gesture
    /// recognizer claimed it.
    bool press(Point root_pt, MouseButton button, uint16_t modifiers, int click_count);

    /// The pointer moved. With a captured view it is a drag, with a button
    /// held but nothing captured only a position update, otherwise a hover.
    void motion(Point root_pt, uint16_t modifiers);

    /// As above, for a platform that reports with each motion which buttons
    /// are down (`held_mask`, in `button_bit` bits). A held button the mask
    /// shows up lost its release: it is no longer held and its press ends,
    /// and when it held the capture, the captured view gets a cancel, not a
    /// release, so no click fires. Returns true when that ended the capture,
    /// so the host should release the platform pointer.
    bool motion(Point root_pt, uint16_t modifiers, std::uint8_t held_mask);

    /// A button came up at `root_pt`; ends its press however it was routed.
    /// Returns true when it ended the capture.
    bool release(Point root_pt, MouseButton button, uint16_t modifiers);

    /// Ends the captured press without a release; see `cancel_host_press`.
    /// With `buttons_lost` (focus went elsewhere, so releases may never come)
    /// no button counts as held any more.
    void cancel(uint16_t modifiers, bool buttons_lost);

    /// The button holding the capture, or `none`.
    MouseButton button() const noexcept { return button_; }
    /// Whether any button is physically held.
    bool any_held() const noexcept { return held_ != 0; }

private:
    bool input_stopped() noexcept;
    bool gesture_owns(MousePhase phase, uint16_t modifiers);
    void open_press(MouseButton button, Point root_pt, uint16_t modifiers);
    void close_press(MouseButton button);

    View* root_;
    std::weak_ptr<const std::uint64_t> root_alive_;
    std::shared_ptr<std::atomic<bool>> alive_ = std::make_shared<std::atomic<bool>>(true);
    ViewCapture capture_;
    MouseButton button_ = MouseButton::none;
    std::uint8_t held_ = 0;
    // Press records this session opened on its root and has not ended, as
    // `button_bit` bits; its destructor ends them.
    std::uint8_t opened_ = 0;
    Point point_{};
    int click_count_ = 1;
};

/// A mouse or pen button went down at `root_pt`, whatever the press reaches:
/// nothing, a disabled view, an overlay that consumes it, or a recognizer
/// that claims it. Records the button as physically down, owned by no view,
/// until `end_pointer_press`, `deliver_mouse_up`, `deliver_mouse_cancel` or a
/// buttonless move ends it, so no stationary hover runs meanwhile. A host
/// calls it first on every press; `deliver_mouse_down` then gives the press
/// its view.
void note_pointer_press(View& root, Point root_pt, uint16_t modifiers,
                        MouseButton button, const PointerAttributes& pointer);

/// The open ComboBox dropdown in `root` while its combo is effectively enabled,
/// else null. Hosts route press, wheel and hover straight to an open dropdown
/// ahead of hit testing; a disabled combo must not take them.
ComboBox* enabled_open_popup_in(View& root);

/// Host hooks the portable wheel router calls back into. Kept as a struct so
/// a new hook can be threaded in without re-touching every call site.
struct WheelHost {
    /// Invoked after a wheel event mutates the tree (a scroll pane scrolled, a
    /// value widget stepped, a combo popup scrolled) so the host can schedule a
    /// repaint. The standalone window host wires this to `-setNeedsDisplay:`;
    /// the plugin host drives its own CVDisplayLink frame pump and passes an
    /// empty callback (no-op). Empty is always safe.
    std::function<void()> request_repaint;
};

/// Route one wheel/scroll tick to the view tree rooted at `root`.
///
/// This is the mouse-wheel verb shared by the macOS standalone and plugin
/// hosts. Before it existed the identical routing lived inline in both, and
/// drifted. The precedence, asserted by test_pointer_delivery.cpp, is:
///   1. an open ComboBox popup whose (flip/scroll/clamp-aware) rect contains
///      `root_pt` consumes the wheel to scroll its item list;
///   2. with no hit-testable view under the point, the nearest wheel-scroll
///      container under the cursor scrolls (so an empty scroll-pane background
///      still scrolls without a click first);
///   3. a value widget under the cursor (`wants_wheel_value`) steps its value,
///      taking precedence over any enclosing ScrollView;
///   4. otherwise the wheel bubbles up: the nearest `wants_wheel_scroll`
///      ancestor scrolls and stops the walk, while each ancestor that
///      registered `on_pointer_event` also receives the event (W3C wheel
///      bubble; handlers self-filter on `MouseEvent::is_wheel`);
///   5. with no consumer, the deepest hit receives the event for any default.
///
/// `root_pt` is in root-view space (design-viewport inverse already applied by
/// the host). `scroll_delta_y` is Pulp-convention (already negated from
/// NSEvent's bottom-up `scrollingDeltaY`). `host.request_repaint` fires once
/// after any terminal dispatch that mutated the tree.
void deliver_mouse_wheel(View& root, Point root_pt,
                         float scroll_delta_x, float scroll_delta_y,
                         const WheelHost& host);

/// Attribute-carrying wheel delivery. `modifiers` is sampled from the native
/// event so consumers can distinguish Cmd/Ctrl-wheel zoom from ordinary
/// two-finger pan. The overload above remains source-compatible and supplies
/// no modifiers for existing synthetic callers.
void deliver_mouse_wheel(View& root, Point root_pt,
                         float scroll_delta_x, float scroll_delta_y,
                         uint16_t modifiers, const WheelHost& host);

/// What a host knows about a wheel event beyond its deltas. Every MouseEvent
/// the routing builds carries these (`MouseEvent::modifiers`,
/// `MouseEvent::scroll_precise`).
struct WheelAttributes {
    uint16_t modifiers = 0;
    /// False when the deltas count discrete wheel lines rather than points.
    bool precise = true;
    /// See MouseEvent::scroll_pixels_per_line and scroll_by_page.
    float pixels_per_line = MouseEvent::kScrollPixelsPerLine;
    bool by_page = false;

    void apply_to(MouseEvent& event) const {
        event.modifiers = modifiers;
        event.scroll_precise = precise;
        event.scroll_pixels_per_line = pixels_per_line;
        event.scroll_by_page = by_page;
    }
};

/// Wheel delivery with every attribute the host knows; the overloads above
/// forward here with `precise = true`.
void deliver_mouse_wheel(View& root, Point root_pt, float scroll_delta_x, float scroll_delta_y,
                         const WheelAttributes& attributes, const WheelHost& host);

/// Deliver a press to an already-resolved `target` (the host has done the
/// hit_test, any combo/overlay pre-routing, and the focus protocol before
/// calling in — those steps diverge per platform/host and stay host-side).
///
/// ── Delivery contract (asserted by test_pointer_delivery.cpp) ─────────────
/// The target receives, in this order:
///   1. the MODERN channel — `on_mouse_event(MouseEvent)` with
///      `phase == MousePhase::press`, carrying `modifiers` and `click_count`;
///   2. the LEGACY channel — `on_mouse_down(Point)` (bare local point);
///   3. when `bubble` is true, the W3C pointerdown bubble — every ancestor with
///      an `on_pointer_event` handler receives a copy re-localized to its own
///      space (a wrap-div around a canvas child that wins hit_test still sees
///      the press).
///
/// Liveness is re-checked between every hop: a modern handler can unmount the
/// tree (a React state flip that frees `target`), so no later channel derefs a
/// freed view. Returns true when `target` is still in the tree after delivery,
/// false when it was null on entry, unmounted during delivery, or a guarded
/// overload's host continuation check stopped the stale frame. A guarded caller
/// must clear its captured slot only if it still owns the same generation.
///
/// `bubble` defaults to true (the normal press path and the plugin host).
/// The standalone host's overlay-click path passes false to preserve its
/// historical no-bubble behavior; see the call site for the rationale.
bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count = 1,
                        bool bubble = true);

/// Button-aware overload; the original ABI remains the left-button wrapper.
bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count, bool bubble,
                        MouseButton button);

/// Optional host-owned continuation check for re-entrant press delivery. The
/// Windows host binds this to its pointer-session generation so a modern press
/// callback that synchronously cancels/replaces the session stops before the
/// legacy channel or ancestor bubble. Empty means always continue.
struct MouseDownHost {
    std::function<bool()> should_continue;
};

/// Guarded button-aware overload. Existing overloads remain ABI-compatible
/// wrappers with an empty host.
bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count, bool bubble,
                        MouseButton button, const MouseDownHost& host);

/// Attribute-carrying overload. The press is where a widget latches the device
/// it is being driven by — a Knob deciding a touch needs a coarser slop than a
/// mouse, a paint surface reading `pressure`. Every overload above delivers a
/// default mouse pointer, so a caller that never opts in is unchanged.
bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count, bool bubble,
                        MouseButton button, const MouseDownHost& host,
                        const PointerAttributes& pointer);

/// Host hooks the portable mouse-up router calls back into. Like WheelHost,
/// kept as a struct so the click-firing seam can gain hooks without re-touching
/// every call site.
struct MouseUpHost {
    /// Invoked exactly when the release lands on the SAME view the press
    /// captured (`released == target`, the click-suppression rule: a press on A
    /// that releases over B is NOT a click). `click_handler` is the nearest
    /// `on_click` up the chain from the press target (target inclusive),
    /// resolved and captured BEFORE `on_mouse_up` runs so it survives the target
    /// unmounting during up delivery; it may be empty. `clicked_id` / `modifiers`
    /// carry the immediate hit's id and key state for an optional global-click
    /// report.
    ///
    /// The standalone host defers this behind its `_deferredClickAlive` liveness
    /// token and additionally fires `View::on_global_click`; the plugin host
    /// invokes `click_handler` synchronously and ignores the global-click report
    /// (it has no such path in a DAW editor). Empty is safe — the click is
    /// simply dropped.
    std::function<void(const std::function<void()>& click_handler,
                       const std::string& clicked_id,
                       uint16_t modifiers)>
        fire_click;
};

/// Deliver a release for an in-flight gesture captured on `target`.
///
/// ── Delivery contract (asserted by test_pointer_delivery.cpp) ─────────────
///   1. resolve `released = root.hit_test(root_pt)` and capture the nearest
///      `on_click` up from `target` BEFORE any delivery;
///   2. the LEGACY channel — `on_mouse_up(Point)` (bare local point);
///   3. the MODERN channel — `on_mouse_event(MouseEvent)` with
///      `phase == MousePhase::release`;
///   4. the W3C pointerup bubble to every `on_pointer_event` ancestor in its
///      own space;
///   5. if `released == target`, `host.fire_click(click_handler, id, modifiers)`
///      — the same-target click-suppression rule.
///
/// Up is LEGACY-before-modern (opposite of drag) because that is the order both
/// mac hosts have always delivered it. Liveness is re-checked before the modern
/// and bubble derefs; the fire-click DECISION uses the captured pointers and
/// runs regardless of an intervening unmount (the standalone token guards the
/// deferred call, the plugin call is synchronous). No-op when `target` is null
/// or not in the tree.
void deliver_mouse_up(View& root, View* target, Point root_pt,
                      uint16_t modifiers, int click_count,
                      const MouseUpHost& host);

/// Button-aware overload; the original ABI remains the left-button wrapper.
void deliver_mouse_up(View& root, View* target, Point root_pt,
                      uint16_t modifiers, int click_count,
                      const MouseUpHost& host, MouseButton button);

/// Attribute-carrying overload. A release that reported `mouse` after a `touch`
/// press leaves a widget unable to match the two halves of one gesture, so the
/// device travels with the release too. Both overloads above deliver a default
/// mouse pointer.
void deliver_mouse_up(View& root, View* target, Point root_pt,
                      uint16_t modifiers, int click_count,
                      const MouseUpHost& host, MouseButton button,
                      const PointerAttributes& pointer);

/// Cancel an in-flight gesture through the same identity-safe terminal router
/// as `deliver_mouse_up`. The legacy channel receives `on_mouse_cancel`, the
/// modern event and ancestor bubble carry `is_cancelled`, and clicks are always
/// suppressed. Keeping cancellation here ensures release and cancel share the
/// same pre-callback ancestor snapshot and liveness checks.
void deliver_mouse_cancel(View& root, View* target, Point root_pt,
                          uint16_t modifiers, int click_count,
                          MouseButton button,
                          const PointerAttributes& pointer = {});

/// Close the press bracket when a recognizer CLAIMS the pointer mid-gesture,
/// after a press was already delivered to `target`.
///
/// The host stops its own delivery at that point (see `should_yield_to_gesture`)
/// but the press it already delivered is still outstanding: a Knob opens
/// `on_gesture_begin` and relative-mouse mode on press and clears them only on
/// release, so bailing bare strands beginEdit with no endEdit — a stuck
/// automation touch and a hidden cursor. Callers must clear their captured
/// drag-target slot before invoking this user-callback pipeline, so a callback
/// exception or a gesture that later goes terminal cannot retry or resume the
/// raw drag with a position jump.
///
/// Runs the FULL release pipeline rather than a bare `on_mouse_up`, because the
/// press ran the full press pipeline: a legacy-only close leaves the modern
/// channel and the pointerdown bubble unmatched, and modern-only consumers
/// stay stuck (`VirtualList` clears `dragging_scrollbar_` solely on an event
/// with `is_down == false`). No click is fired — a handoff is not a click.
///
/// Delivered as a RELEASE, not a cancellation. A takeover is arguably
/// `pointercancel` (`MouseEvent::is_cancelled` and `View::on_mouse_cancel`
/// exist for it), which would let a cancellation-aware control roll its partial
/// drag back instead of committing it. It stays a release because that is what
/// every path does today — `View::simulate_drag` closes its own mid-loop claim
/// the same way — and splitting the hosts off from the portable simulation
/// would reintroduce the host-vs-headless divergence this seam removes.
/// Changing it means teaching the release pipeline a cancel mode and moving
/// all three call paths together.
///
/// No-op when `target` is null or no longer in the tree.
void deliver_gesture_handoff(View& root, View* target, Point root_pt,
                             uint16_t modifiers, int click_count);

/// Handoff for a known button and pointer. Only that pointer's press on that
/// button ends; the overload above is the primary pointer's left button.
void deliver_gesture_handoff(View& root, View* target, Point root_pt, uint16_t modifiers,
                             int click_count, MouseButton button,
                             const PointerAttributes& pointer);

/// The pointer's `button` came back up, and no release is being delivered for
/// it: the pressed view already left the tree, a gesture took the press over,
/// or the press was refused. Ends the press record `deliver_mouse_down` opened
/// so modifier-key changes stop reaching that view. `deliver_mouse_up` and
/// `deliver_mouse_cancel` end it themselves.
void end_pointer_press(View& root, MouseButton button, const PointerAttributes& pointer);

}  // namespace vellum::view
