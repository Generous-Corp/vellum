#include <vellum/view/pointer_dispatch.hpp>

#include <vellum/view/overlay_dismissal.hpp>

#include <vellum/view/ui_components.hpp>  // ScrollView
#include <vellum/view/view_lifecycle.hpp>
#include "pointer_dispatch_internal.hpp"

#include <algorithm>
#include <atomic>
#include <memory>
#include <utility>
#include <string>
#include <functional>
#include <cmath>
#include <vector>

namespace vellum::view {

Point point_to_local(Point root_pos, View* target, View* root) {
    // Convert root-local `root_pos` into `target`'s local-pre-scale
    // coordinates, accounting for the root and every descendant's set_scale
    // transform and transform origin. Each step works in its parent's already-
    // unscaled coordinates, matching the nested canvas transform used for paint.
    if (!target || !root) return root_pos;

    std::vector<View*> chain;
    for (auto* v = target; v && v != root; v = v->parent()) chain.push_back(v);
    std::reverse(chain.begin(), chain.end());  // root_child .. target

    auto local = root_pos;

    if (!root->inverse_scale_transform(local)) return {};

    // `root_pos` is already root-local, so root's own bounds offset is NOT
    // subtracted — but a root ScrollView still paints its children shifted by
    // -scroll (and ScrollView::hit_test adds +scroll), so peel that off too.
    // Missing this made a widget jump on drag once the page was scrolled.
    if (auto* root_sv = dynamic_cast<ScrollView*>(root)) {
        local.x += root_sv->scroll_x();
        local.y += root_sv->scroll_y();
    }
    for (auto* v : chain) {
        local.x -= v->bounds().x;
        local.y -= v->bounds().y;
        if (!v->inverse_scale_transform(local)) return {};
        if (auto* sv = dynamic_cast<ScrollView*>(v)) {
            local.x += sv->scroll_x();
            local.y += sv->scroll_y();
        }
    }
    return local;
}

bool dispatch_context_menu(View& root, Point root_pos) {
    return dispatch_context_menu(root, root.hit_test(root_pos), root_pos);
}

bool dispatch_context_menu(View& root, View* target, Point root_pos) {
    // `contextmenu` BUBBLES in the DOM, and real pages depend on it: the
    // handler is routinely on a wrapper while the ink on top is a child canvas
    // or an absolutely-positioned overlay with no listener of its own. Without
    // this walk the hit test lands on that child, finds no callback, and the
    // gesture is dropped -- the wrapper's handler never runs even though the
    // press was inside it. Every other pointer verb in this file already walks
    // target-to-root for the same reason.
    //
    // The NEAREST handler wins and the walk stops there, matching the single
    // on_context_menu slot a View carries; this is a bubble to the first
    // listener, not a fan-out to every ancestor.
    for (auto* view = target; view != nullptr;
         view = (view == &root) ? nullptr : view->parent()) {
        if (!view->on_context_menu) continue;
        auto callback = view->on_context_menu;
        callback(point_to_local(root_pos, view, &root));
        return true;
    }
    return false;
}

bool should_yield_to_gesture(View& root, const MouseEvent& event) {
    // Dispatch first and unconditionally — the arbiter must see every event to
    // advance its session — then gate the caller's delivery on a real CLAIM.
    const bool consumed = root.dispatch_gesture_pointer_event(event);
    return consumed && root.gesture_claimed_pointer();
}

namespace {
// Pointer-compare only, so it is safe to call with a `needle` that points at
// freed memory: a captured drag target can be unmounted (and destroyed) between
// the press and the next event of the same gesture. Internal — the platform
// hosts have their own copy under their own name; this one guards the shared
// delivery below, including BETWEEN channels (a modern handler may unmount the
// very view the legacy handler is about to be called on).
bool still_in_tree(View* needle, View* root) {
    if (!needle || !root) return false;
    if (needle == root) return true;
    for (size_t i = 0; i < root->child_count(); ++i)
        if (still_in_tree(needle, root->child_at(i))) return true;
    return false;
}

std::vector<ViewCapture> capture_path_to_root(View* view) {
    std::vector<ViewCapture> path;
    for (auto* current = view; current; current = current->parent()) {
        ViewCapture capture;
        capture.set(current);
        path.push_back(capture);
    }
    return path;
}

void dispatch_dom_pointer_path(View& root,
                               const std::vector<ViewCapture>& path,
                               const MouseEvent& event,
                               bool moving) {
    bool has_origin = false;
    for (const auto& capture : path) {
        auto* view = capture.live_in(root);
        if (!view) continue;
        auto callback = moving ? view->on_dom_pointer_move_event
                               : view->on_dom_pointer_event;
        if (!callback) continue;
        MouseEvent local_event = event;
        local_event.position = point_to_local(event.window_position, view, &root);
        callback(local_event, !has_origin);
        has_origin = true;
    }
}

// Blur every root-local focus holder except `keep`. Focus callbacks may
// synchronously claim a replacement (IME commit is the common case), so a
// single snapshot is insufficient. The bounded fallback guarantees hostile
// callbacks cannot spin forever while still leaving a focus slot latched.
void deliver_focus_change(View& root, const ViewCapture& capture, bool gained, FocusCause cause) {
    View* view = capture.live_in(root);
    if (!view) return;
    const auto ancestors = capture_path_to_root(view->parent());
    {
        DispatchLease lease(*view);
        view->on_focus_changed(gained, cause);
        if (capture.live_in(root)) {
            auto hook = view->on_focus_event;
            if (hook) hook(gained, cause);
        }
    }
    if (!capture.live_in(root)) return;
    for (const auto& ancestor_capture : ancestors) {
        View* ancestor = ancestor_capture.live_in(root);
        View* child = capture.live_in(root);
        if (!ancestor || !child) continue;
        DispatchLease lease(*ancestor);
        ancestor->on_descendant_focus_changed(*child, gained, cause);
        if (ancestor_capture.live_in(root)) {
            auto hook = ancestor->on_descendant_focus_event;
            if (hook) hook(*child, gained, cause);
        }
    }
}

bool drain_root_focus(View& root, const ViewCapture& protected_target,
                      bool keep_protected_target, FocusCause cause) {
    constexpr size_t kMaxReentrantFocusHops = 64;
    for (size_t hop = 0; hop < kMaxReentrantFocusHops; ++hop) {
        View* live_target = protected_target.has_value()
                                ? protected_target.live_in(root)
                                : nullptr;
        if (protected_target.has_value() && !live_target) return false;
        View* keep = keep_protected_target ? live_target : nullptr;

        auto& focus = root.interaction().focused_input;
        View* current = focus;
        if (!current || current == keep) return true;
        if (!still_in_tree(current, &root)) {
            focus = nullptr;
            if (View::focused_input_ == current)
                View::focused_input_ = nullptr;
            continue;
        }

        ViewCapture current_capture;
        current_capture.set(current);
        current->release_input_focus();
        deliver_focus_change(root, current_capture, false, cause);
    }

    // Pathological focus callbacks can form a cycle. Do not call the virtual
    // callback again here; force-clear the final root slot and base visual
    // state without giving the cycle another chance to relatch.
    auto& focus = root.interaction().focused_input;
    View* live_target = protected_target.has_value()
                            ? protected_target.live_in(root)
                            : nullptr;
    if (protected_target.has_value() && !live_target) return false;
    View* keep = keep_protected_target ? live_target : nullptr;
    View* current = focus;
    if (current && current != keep) {
        if (still_in_tree(current, &root)) {
            ViewCapture current_capture;
            current_capture.set(current);
            // The blur hook is user code and may remove and destroy `current`.
            // The lease keeps its storage alive; the capture tells us whether
            // it is still the same view in the same tree afterwards.
            DispatchLease lease(*current);
            current->release_input_focus();
            if (View* live_current = current_capture.live_in(root))
                live_current->View::on_focus_changed(false);
        } else {
            focus = nullptr;
            if (View::focused_input_ == current)
                View::focused_input_ = nullptr;
        }
    }
    return !protected_target.has_value() || protected_target.live_in(root);
}
}  // namespace

void dispatch_dom_pointer_event(View& root, View* target,
                                const MouseEvent& event, bool moving,
                                bool bubble) {
    if (!target || !still_in_tree(target, &root)) return;
    detail::ScopedDomPointerToken dispatch_token;
    ViewCapture target_capture;
    target_capture.set(target);
    target->on_mouse_event(event);
    target = target_capture.live_in(root);
    if (!target) return;
    auto path = capture_path_to_root(target);
    if (!bubble && path.size() > 1) path.resize(1);
    dispatch_dom_pointer_path(root, path, event, moving);
}

bool yield_to_gesture_with_handoff(View& root, View*& drag_target,
                                   const MouseEvent& event, int click_count) {
    if (event.button != MouseButton::left ||
        !should_yield_to_gesture(root, event))
        return false;

    View* handoff_target = drag_target;
    drag_target = nullptr;
    if (event.phase != MousePhase::press) {
        // The claimed pointer's own identity, so only its press capture ends.
        PointerAttributes pointer;
        pointer.type = event.pointer_type;
        pointer.pressure = event.pressure;
        pointer.pointer_id = event.pointer_id;
        pointer.altitude_angle = event.altitude_angle;
        pointer.azimuth_angle = event.azimuth_angle;
        deliver_gesture_handoff(root, handoff_target, event.window_position,
                                event.modifiers, click_count, event.button, pointer);
    }
    return true;
}

bool transfer_input_focus(View& root, View* target) {
    return transfer_input_focus(root, target, FocusCause::programmatic);
}

bool transfer_input_focus(View& root, View* target, FocusCause cause) {
    if (target && !still_in_tree(target, &root)) return false;
    ViewCapture target_capture;
    target_capture.set(target);
    const bool target_focusable = target && target->focusable() && target->effectively_enabled();
    // A disabled target leaves the current focus alone. An enabled target
    // that simply cannot take focus still blurs the focused view, as a click
    // on empty space does.
    if (target && !target->effectively_enabled()) return true;
    if (!drain_root_focus(root, target_capture, target_focusable, cause)) return false;
    if (!target) return false;
    target = target_capture.live_in(root);
    if (!target) return false;
    if (!target_focusable) return true;
    if (root.interaction().focused_input == target) return true;

    {
        // The gain hook may remove and destroy `target`. Hold its storage for
        // the call; the capture below decides whether it is still the same
        // view, still in this tree.
        DispatchLease lease(*target);
        deliver_focus_change(root, target_capture, true, cause);
    }
    target = target_capture.live_in(root);
    if (!target) return false;
    // A gain callback may also claim a replacement. The explicit clicked
    // target still wins; blur that replacement before publishing the target.
    if (!drain_root_focus(root, target_capture, true, cause)) return false;
    target = target_capture.live_in(root);
    if (!target) return false;
    target->claim_input_focus();
    return target_capture.live_in(root) != nullptr;
}

namespace {

using PressRecord = View::RootInteractionState::PressRecord;

void note_pressed_target(View& root, int pointer_id, MouseButton button,
                         const ViewCapture& target) {
    auto& records = root.tree_interaction().pressed_targets;
    for (auto& record : records) {
        if (record.pointer_id == pointer_id && record.button == button) {
            record.capture = target;
            record.captured = true;
            return;
        }
    }
    PressRecord record;
    record.pointer_id = pointer_id;
    record.button = button;
    record.capture = target;
    records.push_back(record);
}

// The button came back up: its press is over.
void clear_pressed_target(View& root, int pointer_id, MouseButton button) {
    auto& records = root.tree_interaction().pressed_targets;
    records.erase(std::remove_if(records.begin(), records.end(),
                                 [&](const PressRecord& r) {
                                     return r.pointer_id == pointer_id && r.button == button;
                                 }),
                  records.end());
}

// A buttonless move: every button of this pointer is up.
void clear_pointer_presses(View& root, int pointer_id) {
    auto& records = root.tree_interaction().pressed_targets;
    records.erase(std::remove_if(records.begin(), records.end(),
                                 [&](const PressRecord& r) { return r.pointer_id == pointer_id; }),
                  records.end());
}

// A press, drag or release puts a mouse or pen at `root_pt`: it is where the
// pointer hovers once its buttons are up. A finger that lifts hovers nowhere,
// so touch leaves the record alone.
void note_physical_pointer(View& root, Point root_pt, uint16_t modifiers,
                           const PointerAttributes& pointer) {
    if (pointer.type == PointerType::touch) return;
    auto& hover = root.tree_interaction().hover_pointer;
    hover.position = root_pt;
    hover.over_surface = root.local_bounds().contains(root_pt);
    hover.modifiers = modifiers;
    hover.type = pointer.type;
    hover.pointer_id = pointer.pointer_id;
    hover.pressure = pointer.pressure;
    hover.altitude_angle = pointer.altitude_angle;
    hover.azimuth_angle = pointer.azimuth_angle;
}

// True while any button of `pointer_id` is physically down, whether or not a
// view still owns the press.
bool pointer_has_button_down(View& root, int pointer_id) {
    for (const auto& record : root.tree_interaction().pressed_targets)
        if (record.pointer_id == pointer_id) return true;
    return false;
}

// True when `target` and its ancestors up to `root` are exactly the views in
// `path`, hit view first.
bool same_hover_path(View& root, const std::vector<ViewCapture>& path, View* target) {
    std::size_t i = 0;
    for (View* view = target; view; view = view->parent()) {
        if (i >= path.size() || path[i].live_in(root) != view) return false;
        ++i;
        if (view == &root) break;
    }
    return i == path.size();
}

// A recognizer took the press over: the view no longer owns the gesture, but
// the button is still down.
void end_press_capture(View& root, int pointer_id, MouseButton button) {
    for (auto& record : root.tree_interaction().pressed_targets) {
        if (record.pointer_id == pointer_id && record.button == button) {
            record.capture.reset();
            record.captured = false;
        }
    }
}

} // namespace

View* focused_input_under_root(View& root) {
    View* focused = root.interaction().focused_input;
    return still_in_tree(focused, &root) ? focused : nullptr;
}

bool deliver_modifier_keys_changed(View& root, Modifiers modifiers) {
    if (root.drop_stopped_input()) return false;
    // A hover synthesized for a still pointer carries the keys held now, not
    // the ones its last move carried.
    root.tree_interaction().hover_pointer.modifiers = modifiers;
    std::vector<ViewCapture> receivers;
    {
        ViewCapture focused;
        focused.set(focused_input_under_root(root));
        if (focused.has_value()) receivers.push_back(focused);
    }
    for (const auto& record : root.tree_interaction().pressed_targets)
        if (record.captured) receivers.push_back(record.capture);

    bool delivered = false;
    std::vector<View*> seen;
    for (const auto& capture : receivers) {
        // Re-resolve each one: a handler may unmount a later receiver.
        View* view = capture.live_in(root);
        if (!view || std::find(seen.begin(), seen.end(), view) != seen.end())
            continue;
        seen.push_back(view);
        if (!view->effectively_enabled()) continue;
        view->on_modifier_keys_changed(modifiers);
        delivered = true;
    }
    return delivered;
}

bool deliver_key_event(View& target, const KeyEvent& event) {
    if (target.drop_stopped_input() || !target.effectively_enabled())
        return false;
    return target.on_key_event(event);
}

bool deliver_text_input(View& target, const TextInputEvent& event) {
    if (target.drop_stopped_input() || !target.effectively_enabled())
        return false;
    target.on_text_input(event);
    return true;
}

void deliver_hover_move(View& root, Point root_pt, uint16_t modifiers) {
    deliver_hover_move(root, root_pt, modifiers, PointerAttributes{});
}

void deliver_hover_move(View& root, Point root_pt, uint16_t modifiers,
                        const PointerAttributes& pointer) {
    if (root.drop_stopped_input()) return;
    // 1. Hover STATE first, so a handler reading `is_hovered()` during the
    //    dispatch below sees the state this same move established.
    // A buttonless move means this pointer's button is up. Dropping its press
    // record here heals a host that lost the release.
    clear_pointer_presses(root, pointer.pointer_id);
    {
        // The device and keys this hover came from, so a hover synthesized
        // later for the same still pointer can say the same. simulate_hover
        // records the position and the hovered path.
        auto& hover = root.tree_interaction().hover_pointer;
        hover.modifiers = modifiers;
        hover.type = pointer.type;
        hover.pointer_id = pointer.pointer_id;
        hover.pressure = pointer.pressure;
        hover.altitude_angle = pointer.altitude_angle;
        hover.azimuth_angle = pointer.azimuth_angle;
    }
    root.simulate_hover(root_pt);

    // 2. Hit-test AFTER the state pass: an `on_hover_move` handler is allowed
    //    to restructure the tree, and a target captured before it ran could
    //    already be detached. An open overlay answers first, exactly as it does
    //    for a press, so a row of an open menu sees the move that is over it.
    auto* target = hover_target_at(root, root_pt);
    if (!target) return;

    MouseEvent me;
    me.position = point_to_local(root_pt, target, &root);
    me.window_position = root_pt;
    // A hover has no button down. `none` (not the `left` default) is what keeps
    // a handler from reading this as the primary button being held.
    me.button = MouseButton::none;
    me.modifiers = modifiers;
    me.click_count = 0;
    me.is_down = false;
    me.phase = MousePhase::hover;
    me.pointer_type = pointer.type;
    me.pressure = pointer.pressure;
    me.pointer_id = pointer.pointer_id;
    me.altitude_angle = pointer.altitude_angle;
    me.azimuth_angle = pointer.azimuth_angle;
    me.movement_x = pointer.movement_x;
    me.movement_y = pointer.movement_y;
    me.has_movement_delta = pointer.has_movement_delta;

    // 3. Modern + JS channels. `moving` selects the pointer-MOVE callback, the
    //    one a scripted `pointermove` / `mousemove` listener is bound to.
    dispatch_dom_pointer_event(root, target, me, /*moving=*/true);
}

namespace {
// Two hover positions in a view are the same when each coordinate is equal or
// both are not finite. A position that cannot be resolved (a non-finite
// geometry on the path) therefore changes once and then settles, instead of
// differing from itself on every frame.
bool same_coordinate(float a, float b) {
    return a == b || (!std::isfinite(a) && !std::isfinite(b));
}
}  // namespace

void note_pointer_press(View& root, Point root_pt, uint16_t modifiers,
                        MouseButton button, const PointerAttributes& pointer) {
    note_physical_pointer(root, root_pt, modifiers, pointer);
    auto& records = root.tree_interaction().pressed_targets;
    for (const auto& record : records)
        if (record.pointer_id == pointer.pointer_id && record.button == button) return;
    PressRecord record;
    record.pointer_id = pointer.pointer_id;
    record.button = button;
    record.captured = false;
    records.push_back(record);
}

void deliver_host_pointer_motion(View& root, Point root_pt, uint16_t modifiers,
                                 View* capture, MouseButton capture_button,
                                 int click_count, bool button_held) {
    if (capture) {
        deliver_mouse_drag(root, capture, root_pt, modifiers, click_count,
                           PointerType::mouse, 0.5f, capture_button);
        return;
    }
    if (button_held) {
        // A buttonless move would read the held button as up and drop its
        // press record; this one only moves the pointer.
        note_physical_pointer(root, root_pt, modifiers, PointerAttributes{});
        return;
    }
    deliver_hover_move(root, root_pt, modifiers);
}

namespace {
// Tells a gesture recognizer and the captured view that the press is over
// without a release. Runs callbacks; touches no press record of its own.
void cancel_captured_press(View& root, Point root_pt, uint16_t modifiers, View* capture,
                           MouseButton capture_button, int click_count) {
    if (capture_button == MouseButton::left) {
        MouseEvent event;
        event.position = root_pt;
        event.window_position = root_pt;
        event.phase = MousePhase::release;
        event.is_cancelled = true;
        root.dispatch_gesture_pointer_event(event);
    }
    if (capture)
        deliver_mouse_cancel(root, capture, root_pt, modifiers, click_count, capture_button);
}
}  // namespace

void cancel_host_press(View& root, Point root_pt, uint16_t modifiers, View* capture,
                       MouseButton capture_button, int click_count, bool buttons_lost) {
    if (root.drop_stopped_input()) return;
    // Lost buttons are up before any callback runs, so whatever a callback
    // destroys, no press record outlives them.
    if (buttons_lost) clear_pointer_presses(root, 0);
    cancel_captured_press(root, root_pt, modifiers, capture, capture_button, click_count);
    if (!buttons_lost && capture_button != MouseButton::none) {
        // The cancel ended the view's press; the button itself is still down.
        note_pointer_press(root, root_pt, modifiers, capture_button, PointerAttributes{});
    }
}

std::uint8_t HostPointerSession::button_bit(MouseButton button) noexcept {
    switch (button) {
        case MouseButton::left: return 1u << 0;
        case MouseButton::right: return 1u << 1;
        case MouseButton::middle: return 1u << 2;
        default: return 0;
    }
}

HostPointerSession::~HostPointerSession() {
    alive_->store(false, std::memory_order_release);
    // Every press record this session opened on its root and has not ended
    // would outlive it, with nothing left to end it, so they end here, unless
    // the root itself is already gone.
    if (root_alive_.expired()) return;
    for (MouseButton button : {MouseButton::left, MouseButton::right, MouseButton::middle})
        if (opened_ & button_bit(button))
            end_pointer_press(*root_, button, PointerAttributes{});
}

// The session's press records on its root. Each is opened or ended here, and
// always before the next callback runs, so the root matches the session's own
// state at every point a callback could destroy it.
void HostPointerSession::open_press(MouseButton button, Point root_pt, uint16_t modifiers) {
    note_pointer_press(*root_, root_pt, modifiers, button, PointerAttributes{});
    opened_ |= button_bit(button);
}

void HostPointerSession::close_press(MouseButton button) {
    end_pointer_press(*root_, button, PointerAttributes{});
    opened_ &= static_cast<std::uint8_t>(~button_bit(button));
}

// Every step below that runs a widget, script or recognizer callback may
// destroy the host that owns this session, and the session with it. Each
// method holds its own copy of the session's token and returns at once, without
// touching a member, when a callback cleared it.
namespace {
bool session_gone(const std::shared_ptr<std::atomic<bool>>& alive) {
    return !alive->load(std::memory_order_acquire);
}
}  // namespace

// Forgets the session's own presses as well when input was stopped.
bool HostPointerSession::input_stopped() noexcept {
    if (!root_->drop_stopped_input()) return false;
    capture_.reset();
    button_ = MouseButton::none;
    held_ = 0;
    opened_ = 0;
    return true;
}

bool HostPointerSession::press(Point root_pt, MouseButton button, uint16_t modifiers,
                               int click_count) {
    if (button == MouseButton::none) return false;
    if (input_stopped()) return false;
    const auto alive = alive_;
    View& root = *root_;
    // The button is held whatever this press reaches: an open dropdown, an
    // overlay that consumes it, a recognizer that claims it, no view at all,
    // or nothing because another button already holds the capture.
    open_press(button, root_pt, modifiers);
    held_ |= button_bit(button);
    if (button_ != MouseButton::none) return false;
    point_ = root_pt;
    if (auto* combo = enabled_open_popup_in(root)) {
        float x = 0, y = 0, w = 0, h = 0;
        if (combo->dropdown_window_rect(x, y, w, h) && Rect{x, y, w, h}.contains(point_)) {
            capture_.set(combo);
            button_ = button;
            click_count_ = click_count;
            deliver_mouse_down(root, combo, root_pt, modifiers, click_count, true, button);
            return !session_gone(alive);
        }
    }
    const auto overlay = route_press_to_active_overlay(root, root_pt);
    if (session_gone(alive) || overlay.consume_press) return false;
    auto* target = overlay.routing == OverlayPressRouting::routed
                       ? overlay.target : root.hit_test(root_pt);
    // A hit_test override is user code too.
    if (session_gone(alive)) return false;
    capture_.set(target);
    if (target) {
        ComboBox::notify_global_click(target);
        if (session_gone(alive)) return false;
    }
    target = capture_.live_in(root);
    if (!target) return false;
    const bool focused = transfer_input_focus(root, target, FocusCause::pointer);
    if (session_gone(alive)) return false;
    if (!focused) {
        capture_.reset();
        return false;
    }
    target = capture_.live_in(root);
    if (!target) return false;
    button_ = button;
    click_count_ = click_count;
    const bool claimed = gesture_owns(MousePhase::press, modifiers);
    if (session_gone(alive)) return false;
    if (claimed) return true;
    if (button == MouseButton::right) {
        const bool menu = dispatch_context_menu(root, target, root_pt);
        if (session_gone(alive)) return false;
        if (menu) {
            capture_.reset();
            button_ = MouseButton::none;
            return false;
        }
    }
    const bool delivered = deliver_mouse_down(root, capture_.live_in(root), root_pt, modifiers,
                                              click_count, true, button);
    if (session_gone(alive)) return false;
    if (!delivered) {
        cancel(modifiers, false);
        return false;
    }
    return true;
}

void HostPointerSession::motion(Point root_pt, uint16_t modifiers) {
    if (input_stopped()) return;
    const auto alive = alive_;
    point_ = root_pt;
    const bool claimed = gesture_owns(MousePhase::drag, modifiers);
    if (session_gone(alive) || claimed) return;
    // With no button held this is a hover, which ends every press of the
    // pointer before its callbacks run.
    if (held_ == 0) opened_ = 0;
    deliver_host_pointer_motion(*root_, root_pt, modifiers, capture_.live_in(*root_), button_,
                                click_count_, held_ != 0);
}

bool HostPointerSession::motion(Point root_pt, uint16_t modifiers, std::uint8_t held_mask) {
    const bool had_capture = button_ != MouseButton::none;
    if (input_stopped()) return had_capture;
    const auto alive = alive_;
    View& root = *root_;
    const std::uint8_t lost = held_ & static_cast<std::uint8_t>(~held_mask);
    bool capture_ended = false;
    if (lost != 0) {
        point_ = root_pt;
        // Settle the session's own state before any callback runs.
        held_ &= held_mask;
        View* target = nullptr;
        MouseButton cancelled = MouseButton::none;
        if (lost & button_bit(button_)) {
            // The capturing button came up unseen: the press is abandoned, so
            // its view hears a cancel and no click.
            target = capture_.live_in(root);
            capture_.reset();
            cancelled = std::exchange(button_, MouseButton::none);
            capture_ended = true;
        }
        const int clicks = click_count_;
        // The lost buttons are up: end their presses before any callback runs,
        // so they end even if a callback destroys this session.
        for (MouseButton button : {MouseButton::left, MouseButton::right, MouseButton::middle})
            if (lost & button_bit(button))
                close_press(button);
        if (capture_ended) {
            cancel_captured_press(root, root_pt, modifiers, target, cancelled, clicks);
            if (session_gone(alive)) return false;
        }
    }
    motion(root_pt, modifiers);
    if (session_gone(alive)) return false;
    return capture_ended;
}

bool HostPointerSession::release(Point root_pt, MouseButton button, uint16_t modifiers) {
    if (button == MouseButton::none) return false;
    const bool had_capture = button_ != MouseButton::none;
    if (input_stopped()) return had_capture;
    const auto alive = alive_;
    View& root = *root_;
    // The button is up: its press ends before any callback runs, so a
    // recognizer or view that destroys this session leaves no press behind.
    held_ &= static_cast<std::uint8_t>(~button_bit(button));
    close_press(button);
    if (button != button_) {
        // A press no view took (consumed, claimed, aimed at nothing) or a second
        // button: nothing to deliver.
        return false;
    }
    point_ = root_pt;
    const bool claimed = gesture_owns(MousePhase::release, modifiers);
    if (session_gone(alive)) return false;
    auto* target = claimed ? nullptr : capture_.live_in(root);
    capture_.reset();
    button_ = MouseButton::none;
    const int clicks = click_count_;
    MouseUpHost host;
    if (button == MouseButton::left)
        host.fire_click = [](const std::function<void()>& click, const std::string&, uint16_t) {
            if (click) click();
        };
    // The press already ended above; the release ends the view's capture of
    // it, and a callback that presses the same button again keeps its press.
    deliver_mouse_up(root, target, root_pt, modifiers, clicks, host, button);
    return !session_gone(alive);
}

void HostPointerSession::cancel(uint16_t modifiers, bool buttons_lost) {
    if (input_stopped()) return;
    const auto alive = alive_;
    View& root = *root_;
    View* target = capture_.live_in(root);
    capture_.reset();
    const MouseButton button = std::exchange(button_, MouseButton::none);
    const Point point = point_;
    // Settle the session's own state before the cancel runs callbacks.
    if (buttons_lost) {
        // cancel_host_press ends every press of the pointer before its
        // callbacks run.
        held_ = 0;
        opened_ = 0;
        cancel_host_press(root, point, modifiers, target, button, click_count_, true);
        return;
    }
    cancel_captured_press(root, point, modifiers, target, button, click_count_);
    // The button is still held, so its press is recorded again, but only for a
    // session that survived the callbacks: a destroyed one already ended its
    // presses, and nothing would end a record made now.
    if (session_gone(alive) || button == MouseButton::none) return;
    open_press(button, point, modifiers);
}

bool HostPointerSession::gesture_owns(MousePhase phase, uint16_t modifiers) {
    if (button_ != MouseButton::left) return false;
    const auto alive = alive_;
    MouseEvent event;
    event.position = point_;
    event.window_position = point_;
    event.button = button_;
    event.modifiers = modifiers;
    event.phase = phase;
    event.is_down = phase != MousePhase::release;
    auto* target = capture_.live_in(*root_);
    const bool claimed = yield_to_gesture_with_handoff(*root_, target, event, click_count_);
    if (session_gone(alive)) return claimed;
    if (claimed) capture_.reset();
    return claimed;
}

bool settle_stationary_hover_for_frame(View& root, bool needs_repaint) {
    const bool hover_changed = reevaluate_stationary_hover(root);
    return needs_repaint || hover_changed;
}

bool reevaluate_stationary_hover(View& root) {
    if (root.drop_stopped_input()) return false;
    auto& hover = root.tree_interaction().hover_pointer;
    if (!hover.over_surface) return false;
    // A held button owns the pointer, captured or handed off; hover waits for
    // every button of it to come up.
    if (pointer_has_button_down(root, hover.pointer_id)) return false;

    const Point pointer = hover.position;
    View* target = hover_target_at(root, pointer);
    if (!same_hover_path(root, hover.path, target)) {
        // The view under the pointer, or its path to the root, changed: run the
        // full hover pass so exit, enter, the positioned move and the script
        // pointermove all fire, as the same device with the keys held now. The
        // pointer did not move, so the move carries no movement delta.
        PointerAttributes device;
        device.type = hover.type;
        device.pointer_id = hover.pointer_id;
        device.pressure = hover.pressure;
        device.altitude_angle = hover.altitude_angle;
        device.azimuth_angle = hover.azimuth_angle;
        deliver_hover_move(root, pointer, hover.modifiers, device);
        return true;
    }
    if (!target) return false;

    // Same view on the same path, but it may have moved under the pointer (a
    // scrolled list row slides past a still pointer).
    const Point local = point_to_local(pointer, target, &root);
    if (same_coordinate(local.x, hover.local.x) && same_coordinate(local.y, hover.local.y))
        return false;
    hover.local = local;
    DispatchLease lease(*target);
    target->on_hover_move(local);
    return true;
}

void deliver_mouse_drag(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count,
                        PointerType pointer_type, float pressure) {
    deliver_mouse_drag(root, target, root_pt, modifiers, click_count,
                       pointer_type, pressure, MouseButton::left);
}

void deliver_mouse_drag(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count,
                        PointerType pointer_type, float pressure,
                        MouseButton button) {
    deliver_mouse_drag(root, target, root_pt, modifiers, click_count, button,
                       PointerAttributes{pointer_type, pressure, 0});
}

void deliver_mouse_drag(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count,
                        MouseButton button, const PointerAttributes& pointer) {
    note_physical_pointer(root, root_pt, modifiers, pointer);
    if (!still_in_tree(target, &root)) return;
    // A drag in flight on a view that has since been disabled gets no further
    // moves; the release that ends the drag is still delivered.
    if (!target->effectively_enabled())
        return;

    ViewCapture target_capture;
    target_capture.set(target);
    const auto bubble_path = capture_path_to_root(target->parent());
    const Point local = point_to_local(root_pt, target, &root);

    // 1. Modern channel. This is the only place a drag carries its modifiers.
    MouseEvent me;
    me.position = local;
    me.window_position = root_pt;
    me.button = button;
    me.modifiers = modifiers;
    me.click_count = click_count;
    me.is_down = true;  // the button is still held during a drag
    me.phase = MousePhase::drag;
    me.pointer_type = pointer.type;
    me.pressure = pointer.pressure;
    me.pointer_id = pointer.pointer_id;
    me.altitude_angle = pointer.altitude_angle;
    me.azimuth_angle = pointer.azimuth_angle;
    me.movement_x = pointer.movement_x;
    me.movement_y = pointer.movement_y;
    me.has_movement_delta = pointer.has_movement_delta;
    dispatch_dom_pointer_event(root, target, me, true);

    // The legacy callbacks carry no button identity and historically mean the
    // primary/left button. Sending right or middle input through them would
    // make an auxiliary drag adjust ordinary knobs as if it were left-dragged.
    if (button != MouseButton::left) return;

    // A modern handler may unmount the tree it was dispatched into (a state
    // change that destroys the widget). Re-validate before the legacy hop.
    target = target_capture.live_in(root);
    if (!target) return;

    // 2. Legacy channel (bare Point; no modifiers). Kept for compatibility.
    target->on_mouse_drag(local);
    target = target_capture.live_in(root);
    if (!target) return;
    auto target_drag = target->on_drag;
    if (target_drag) target_drag(local);
    if (!target_capture.live_in(root)) return;

    // 3. Ancestor bubbling: a presentational leaf is often the hit target while
    // the drag handler lives on an outer wrapper.
    for (const auto& capture : bubble_path) {
        auto* b = capture.live_in(root);
        if (!b) continue;
        auto callback = b->on_drag;
        if (!callback) continue;
        callback(point_to_local(root_pt, b, &root));
    }
}

bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count, bool bubble) {
    return deliver_mouse_down(root, target, root_pt, modifiers, click_count,
                              bubble, MouseButton::left);
}

bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count, bool bubble,
                        MouseButton button) {
    return deliver_mouse_down(root, target, root_pt, modifiers, click_count,
                              bubble, button, MouseDownHost{});
}

bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count, bool bubble,
                        MouseButton button, const MouseDownHost& host) {
    return deliver_mouse_down(root, target, root_pt, modifiers, click_count,
                              bubble, button, host, PointerAttributes{});
}

bool deliver_mouse_down(View& root, View* target, Point root_pt,
                        uint16_t modifiers, int click_count, bool bubble,
                        MouseButton button, const MouseDownHost& host,
                        const PointerAttributes& pointer) {
    // The button is down whatever the press reaches.
    note_pointer_press(root, root_pt, modifiers, button, pointer);
    if (!still_in_tree(target, &root)) return false;
    // A disabled view takes no press and no double-click.
    if (!target->effectively_enabled())
        return false;
    const auto should_continue = [&] {
        return !host.should_continue || host.should_continue();
    };

    ViewCapture target_capture;
    target_capture.set(target);
    note_pressed_target(root, pointer.pointer_id, button, target_capture);
    const auto bubble_path = capture_path_to_root(target->parent());
    const Point local = point_to_local(root_pt, target, &root);

    // 1. Modern channel (press): the only channel carrying modifiers/click_count.
    MouseEvent me;
    me.position = local;
    me.window_position = root_pt;
    me.button = button;
    me.modifiers = modifiers;
    me.click_count = click_count;
    me.is_down = true;
    me.phase = MousePhase::press;
    me.pointer_type = pointer.type;
    me.pressure = pointer.pressure;
    me.pointer_id = pointer.pointer_id;
    me.altitude_angle = pointer.altitude_angle;
    me.azimuth_angle = pointer.azimuth_angle;
    dispatch_dom_pointer_event(root, target, me, false, bubble);

    // A modern handler may unmount the tree it was dispatched into. Re-validate
    // before the legacy hop and the bubble so no channel derefs a freed view.
    target = target_capture.live_in(root);
    if (!should_continue() || !target) return false;

    // 2. Legacy channel (bare Point). It has no button identity, so it remains
    // left-only; right/middle continue to the modern ancestor bubble below.
    if (button == MouseButton::left) {
        target->on_mouse_down(local);
        target = target_capture.live_in(root);
        if (!should_continue() || !target) return false;
    }

    // 3. W3C pointerdown bubble: a wrap-div around a canvas child (which wins
    // hit_test) never sees the press otherwise. Each ancestor gets a copy of the
    // press re-localized to its own space.
    if (bubble) {
        for (const auto& capture : bubble_path) {
            auto* b = capture.live_in(root);
            if (!b) continue;
            // Registered DOM ancestors already received their callback-only
            // delivery in dispatch_dom_pointer_event(). This legacy bubble is
            // only for ordinary C++ on_pointer_event consumers.
            if (b->on_dom_pointer_event) continue;
            auto callback = b->on_pointer_event;
            if (!callback) continue;
            MouseEvent bme = me;
            bme.position = point_to_local(root_pt, b, &root);
            callback(bme);
            if (!should_continue() || !target_capture.live_in(root))
                return false;
        }
    }
    return true;
}

void deliver_mouse_up(View& root, View* target, Point root_pt,
                      uint16_t modifiers, int click_count,
                      const MouseUpHost& host) {
    deliver_mouse_up(root, target, root_pt, modifiers, click_count, host,
                     MouseButton::left);
}

void deliver_mouse_up(View& root, View* target, Point root_pt,
                      uint16_t modifiers, int click_count,
                      const MouseUpHost& host, MouseButton button) {
    deliver_mouse_up(root, target, root_pt, modifiers, click_count, host, button,
                     PointerAttributes{});
}

void end_pointer_press(View& root, MouseButton button, const PointerAttributes& pointer) {
    clear_pressed_target(root, pointer.pointer_id, button);
}

namespace {
// A handoff is delivered as a release, but the button is still down: it ends
// the view's ownership of the press, not the press.
enum class PointerTerminalKind { release, cancel, handoff };

void deliver_pointer_terminal(View& root, View* target, Point root_pt,
                              uint16_t modifiers, int click_count,
                              const MouseUpHost& host, MouseButton button,
                              const PointerAttributes& pointer,
                              PointerTerminalKind kind) {
    note_physical_pointer(root, root_pt, modifiers, pointer);
    // The press is over, or for a handoff no longer the view's, whether or not
    // the target is still around to be told.
    if (kind == PointerTerminalKind::handoff)
        end_press_capture(root, pointer.pointer_id, button);
    else
        clear_pressed_target(root, pointer.pointer_id, button);
    if (!still_in_tree(target, &root)) return;

    const bool cancelled = kind == PointerTerminalKind::cancel;

    ViewCapture target_capture;
    target_capture.set(target);
    const auto bubble_path = capture_path_to_root(target->parent());
    const Point local = point_to_local(root_pt, target, &root);

    // Capture the click decision inputs BEFORE any delivery. `on_mouse_up` can
    // unmount `target`; the deferred/standalone click still needs the handler,
    // id, and the same-target verdict from before it ran.
    const bool released_on_target = !cancelled && root.hit_test(root_pt) == target;
    std::function<void()> click_handler;
    std::string clicked_id;
    if (!cancelled) {
        View* click_target = target;
        while (click_target && !click_target->on_click)
            click_target = click_target->parent();
        click_handler = click_target ? click_target->on_click
                                     : std::function<void()>{};
        clicked_id = target->id();
    }

    // 1. Legacy channel (up is legacy-before-modern, unlike drag). The legacy
    // API has no button field and therefore remains primary/left-only.
    if (button == MouseButton::left) {
        if (cancelled)
            target->on_mouse_cancel(local);
        else
            target->on_mouse_up(local);
    }

    // 2. Modern channel (release). Re-validate — on_mouse_up may have unmounted
    // the target (a React flush on release), which would leave the modern deref
    // and the bubble dangling.
    target = target_capture.live_in(root);
    if (target) {
        MouseEvent me;
        me.position = local;
        me.window_position = root_pt;
        me.button = button;
        me.modifiers = modifiers;
        me.click_count = click_count;
        me.is_down = false;
        me.phase = MousePhase::release;
        me.is_cancelled = cancelled;
        me.pointer_type = pointer.type;
        me.pressure = pointer.pressure;
        me.pointer_id = pointer.pointer_id;
        me.altitude_angle = pointer.altitude_angle;
        me.azimuth_angle = pointer.azimuth_angle;
        dispatch_dom_pointer_event(root, target, me, false);

        // 3. W3C pointerup bubble (mirrors the pointerdown bubble).
        if (target_capture.live_in(root)) {
            for (const auto& capture : bubble_path) {
                auto* b = capture.live_in(root);
                if (!b) continue;
                if (b->on_dom_pointer_event) continue;
                auto callback = b->on_pointer_event;
                if (!callback) continue;
                MouseEvent bme = me;
                bme.position = point_to_local(root_pt, b, &root);
                callback(bme);
                if (!target_capture.live_in(root))
                    break;
            }
        }
    }

    // 4. Same-target click suppression: fire only when the release landed on the
    // press target. The decision uses the captured pointers (matches the host
    // behavior of comparing the captured drag-target), independent of any
    // unmount during delivery — the host's fire_click owns post-teardown safety.
    if (released_on_target && host.fire_click)
        host.fire_click(click_handler, clicked_id, modifiers);
}
}  // namespace

void deliver_mouse_up(View& root, View* target, Point root_pt,
                      uint16_t modifiers, int click_count,
                      const MouseUpHost& host, MouseButton button,
                      const PointerAttributes& pointer) {
    deliver_pointer_terminal(root, target, root_pt, modifiers, click_count,
                             host, button, pointer,
                             PointerTerminalKind::release);
}

void deliver_mouse_cancel(View& root, View* target, Point root_pt,
                          uint16_t modifiers, int click_count,
                          MouseButton button,
                          const PointerAttributes& pointer) {
    deliver_pointer_terminal(root, target, root_pt, modifiers, click_count,
                             MouseUpHost{}, button, pointer,
                             PointerTerminalKind::cancel);
}

ComboBox* enabled_open_popup_in(View& root) {
    auto* combo = ComboBox::active_popup_in(root);
    if (!combo || !combo->effectively_enabled())
        return nullptr;
    // Hit testing skips a hidden view and everything under a hidden ancestor,
    // but an open dropdown keeps its popup rectangle while hidden. Apply the
    // same rule here so a hidden combo's popup takes no input.
    for (const View* v = combo; v != nullptr; v = v->parent())
        if (!v->visible())
            return nullptr;
    return combo;
}

void deliver_mouse_wheel(View& root, Point root_pt,
                         float scroll_delta_x, float scroll_delta_y,
                         const WheelHost& host) {
    deliver_mouse_wheel(root, root_pt, scroll_delta_x, scroll_delta_y,
                        /*modifiers=*/0, host);
}

void deliver_mouse_wheel(View& root, Point root_pt,
                         float scroll_delta_x, float scroll_delta_y,
                         uint16_t modifiers, const WheelHost& host) {
    WheelAttributes attributes;
    attributes.modifiers = modifiers;
    deliver_mouse_wheel(root, root_pt, scroll_delta_x, scroll_delta_y, attributes, host);
}

void deliver_mouse_wheel(View& root, Point root_pt, float scroll_delta_x, float scroll_delta_y,
                         const WheelAttributes& attributes, const WheelHost& host) {
    if (root.drop_stopped_input()) return;
    const uint16_t modifiers = attributes.modifiers;
    const auto repaint = [&] { if (host.request_repaint) host.request_repaint(); };

    // 1. An open ComboBox popup consumes the wheel to scroll its (clamped) item
    // list, ahead of any enclosing ScrollView (whose scroll would close it). The
    // dropdown paints as an overlay with no view backing, so a plain hit_test
    // lands on the sibling underneath — this mirrors the popup bypass so the
    // wheel scrolls the open menu, not the page behind it.
    // THIS root's popup, never the process-wide mirror: a second editor in the
    // same host process must not eat this one's wheel just because it opened a
    // dropdown whose rect happens to overlap the pointer.
    if (auto* combo = enabled_open_popup_in(root)) {
        float ddx = 0, ddy = 0, ddw = 0, ddh = 0;
        if (combo->dropdown_window_rect(ddx, ddy, ddw, ddh) &&
            root_pt.x >= ddx && root_pt.x <= ddx + ddw &&
            root_pt.y >= ddy && root_pt.y <= ddy + ddh) {
            MouseEvent me;
            me.position = point_to_local(root_pt, combo, &root);
            me.window_position = root_pt;
            attributes.apply_to(me);
            me.is_wheel = true;
            me.scroll_delta_x = scroll_delta_x;
            me.scroll_delta_y = scroll_delta_y;
            combo->on_mouse_event(me);
            repaint();
            return;
        }
    }

    // Open overlays answer before the tree: a wheel over a dialog scrolls the
    // dialog, and one outside a modal dialog reaches nothing behind it. See
    // route_passive_pointer for the contract.
    const auto route = route_passive_pointer(root, root_pt);
    if (route.blocked) return;
    auto* target = route.target;
    if (!target) {
        // 2. Hovering over empty background inside a scroll pane returns no hit
        // because there is no hit-testable child under the point. Route it to
        // the scroll container the cursor is over so scrolling works anywhere in
        // the pane without a click first.
        if (auto* scroll = find_wheel_scroll_view_at(root, root_pt)) {
            ViewCapture scroll_capture;
            scroll_capture.set(scroll);
            MouseEvent me;
            me.position = root_pt;
            me.window_position = root_pt;
            attributes.apply_to(me);
            me.is_wheel = true;
            me.scroll_delta_x = scroll_delta_x;
            me.scroll_delta_y = scroll_delta_y;
            scroll->on_mouse_event(me);
            if (auto* live_scroll = scroll_capture.live_in(root))
                live_scroll->layout_children();
            repaint();
        }
        return;
    }

    MouseEvent me;
    me.position = root_pt;
    // Set window_position so a WidgetBridge wheel registrar can emit valid
    // clientX/clientY — without this, JSX `onWheel` handlers that do
    // `e.clientX - rect.left` (e.g. anchor-frequency for trackpad zoom) get
    // `0 - rect.left` and the wrong anchor.
    me.window_position = root_pt;
    attributes.apply_to(me);
    me.is_wheel = true;
    me.scroll_delta_x = scroll_delta_x;
    me.scroll_delta_y = scroll_delta_y;

    // 3. Value widgets (knob / fader / slider / stepper / pan) under the cursor
    // consume the wheel to adjust their value, taking precedence over an
    // enclosing ScrollView — so "hover + scroll" tweaks the control rather than
    // scrolling the page.
    if (target->wants_wheel_value()) {
        target->on_wheel(me.scroll_delta_y);
        repaint();
        return;
    }

    // 4. W3C wheel bubble: dispatch to every ancestor with on_pointer_event set.
    // Each handler self-filters on me.is_wheel (registerPointer short-circuits
    // when is_wheel is true, registerWheel when it is false), so a view that
    // registered both gets both halves and one that registered only one ignores
    // the other. Stopping at the first ancestor with on_pointer_event (an older
    // approach) was wrong: it stopped at a canvas child that registered ONLY
    // pointer events, so the wheel never reached the ancestor wrap-div that
    // registered the zoom handler. A wants_wheel_scroll ancestor still wins and
    // terminates the walk.
    const auto full_path = capture_path_to_root(target);
    // A wheel that resolved inside an open overlay is contained by it: the
    // walk stops at the overlay root, so neither a native handler nor a DOM
    // listener outside the overlay sees a tick that nothing inside consumed
    // (route_passive_pointer, PassivePointerRoute::overlay).
    std::size_t boundary_end = full_path.size();
    if (route.overlay) {
        for (std::size_t index = 0; index < full_path.size(); ++index) {
            if (full_path[index].live_in(root) == route.overlay) {
                boundary_end = index + 1;
                break;
            }
        }
    }
    const std::vector<ViewCapture> bubble_path(
        full_path.begin(),
        full_path.begin() + static_cast<std::ptrdiff_t>(boundary_end));
    const std::string boundary_id =
        route.overlay ? route.overlay->id() : std::string{};
    detail::ScopedWheelBoundary wheel_boundary(route.overlay ? &boundary_id : nullptr);

    // A WidgetBridge wheel registration enters the DOM at exactly one origin.
    // Dispatch from the deepest registered element; __dispatch__ performs the
    // normal DOM ancestor bubble. A native wheel-scrolling view remains the
    // consumption boundary: its own DOM registration still receives the tick,
    // matching an overflow:auto element, while registrations above it must not
    // also act on a tick that scrolls its content.
    std::size_t native_scroll_index = bubble_path.size();
    for (std::size_t index = 0; index < bubble_path.size(); ++index) {
        auto* v = bubble_path[index].live_in(root);
        if (v && v->wants_wheel_scroll()) {
            native_scroll_index = index;
            break;
        }
    }
    const auto dom_dispatch_limit =
        native_scroll_index < bubble_path.size()
            ? native_scroll_index + 1
            : bubble_path.size();
    std::size_t dom_origin_index = bubble_path.size();
    for (std::size_t index = 0; index < dom_dispatch_limit; ++index) {
        const auto& capture = bubble_path[index];
        auto* v = capture.live_in(root);
        if (v && v->on_dom_wheel_event) {
            auto callback = v->on_dom_wheel_event;
            callback(me, true);
            dom_origin_index = index;
            break;
        }
    }
    // `__dispatch__` above owns the DOM Element bubble. Preserve the separate
    // low-level on(id, 'wheel', fn) contract for registered native ancestors
    // without re-entering Element::dispatchEvent and duplicating DOM listeners.
    if (dom_origin_index != bubble_path.size()) {
        for (std::size_t index = dom_origin_index + 1;
             index < dom_dispatch_limit; ++index) {
            auto* v = bubble_path[index].live_in(root);
            if (v && v->on_dom_wheel_event) {
                auto callback = v->on_dom_wheel_event;
                callback(me, false);
            }
        }
    }

    bool deepest_hit_received = false;
    for (const auto& capture : bubble_path) {
        auto* v = capture.live_in(root);
        if (!v) continue;
        if (v->wants_wheel_scroll()) {
            v->on_mouse_event(me);
            if (auto* live_scroll = capture.live_in(root))
                live_scroll->layout_children();
            repaint();
            return;
        }
        if (v->on_pointer_event) {
            v->on_mouse_event(me);
            if (&capture == &bubble_path.front()) deepest_hit_received = true;
        }
    }
    // 5. No ancestor handled the wheel — deliver to the deepest hit so any
    // default behavior still runs. If its pointer callback already received
    // the bubbling wheel above, do not deliver the same native tick twice.
    if (!deepest_hit_received) {
        if (auto* live_target = bubble_path.front().live_in(root))
            live_target->on_mouse_event(me);
    }
    repaint();
}

void deliver_gesture_handoff(View& root, View* target, Point root_pt,
                             uint16_t modifiers, int click_count) {
    deliver_gesture_handoff(root, target, root_pt, modifiers, click_count, MouseButton::left,
                            PointerAttributes{});
}

void deliver_gesture_handoff(View& root, View* target, Point root_pt, uint16_t modifiers,
                             int click_count, MouseButton button,
                             const PointerAttributes& pointer) {
    // Liveness is the terminal pipeline's own precondition, so no separate
    // guard is needed here. Empty MouseUpHost: a handoff must not synthesize a
    // click.
    deliver_pointer_terminal(root, target, root_pt, modifiers, click_count, MouseUpHost{},
                             button, pointer, PointerTerminalKind::handoff);
}

}  // namespace vellum::view
