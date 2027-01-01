// win_plugin_input_router_test.cpp: the Windows editor's pointer and keyboard
// state machine.
//
// This is the point of the extraction. The logic under test used to live in a
// `_WIN32`-only TU, so on Vellum's required macOS gate it was never compiled, let
// alone run: the capture bracket, the generation guard against synchronous
// re-entry, the terminal protocol, and the surrogate-pair text path were all
// verified only by shipping them.
//
// `win_plugin_input_router.hpp` has no Win32 dependency, the native side
// effects are methods on `InputRouterHost`, so a recorder host lets every one
// of those rules run here, on every platform.

#include "framework_test.hpp"

#include <vellum/view/platform/win_plugin_input_router.hpp>
#include <vellum/view/gesture.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <stdexcept>
#include <string>
#include <vector>

using namespace vellum::view;
using vellum::view::win_input::InputRouterHost;
using vellum::view::win_input::PluginInputRouter;
using vellum::view::win_input::utf16_code_point_to_utf8;

namespace {

/// Records the native operations the router asks for, so tests assert on the
/// sequence rather than on whether Windows happened to be underneath.
class RecordingHost : public InputRouterHost {
public:
    explicit RecordingHost(View& root) : root_(root) {}

    View& input_root() noexcept override { return root_; }
    void input_capture_pointer() override {
        ops.emplace_back("capture");
        capture_held = true;
        if (on_capture) on_capture();
    }
    void input_release_pointer_capture() override {
        ops.emplace_back("release");
        capture_held = false;
    }
    void input_take_keyboard_focus() override {
        ops.emplace_back("focus");
        if (on_focus) on_focus();
    }
    bool input_begin_mouse_leave_tracking() override {
        ops.emplace_back("track-leave");
        return leave_tracking_succeeds;
    }
    void input_request_repaint() override { ++repaints; }

    /// Count of a given op in the recorded sequence.
    std::size_t count(const std::string& op) const {
        std::size_t n = 0;
        for (const auto& o : ops)
            if (o == op) ++n;
        return n;
    }

    std::vector<std::string> ops;
    int repaints = 0;
    bool capture_held = false;
    bool leave_tracking_succeeds = true;
    /// Re-entrancy hook: Windows delivers messages from inside SetCapture.
    std::function<void()> on_capture;
    /// Re-entrancy hook: focus transfer can synchronously pump host callbacks.
    std::function<void()> on_focus;

private:
    View& root_;
};

/// A view that counts what it receives and can run a callback mid-dispatch.
class ProbeView : public View {
public:
    // The MODERN channel sees every button; the legacy callbacks below are
    // left-only by design, so `presses` is what a non-left gesture shows up in.
    void on_mouse_event(const MouseEvent& e) override {
        if (e.phase == MousePhase::press) presses.push_back(e.button);
        if (e.is_cancelled) ++cancelled_events;
    }
    void on_mouse_down(Point) override {
        ++downs;
        if (on_down_cb) on_down_cb();
    }
    void on_mouse_up(Point) override {
        ++ups;
        if (throw_on_up) throw std::runtime_error("release callback threw");
    }
    void on_mouse_cancel(Point) override { ++cancels; }
    void on_mouse_drag(Point) override { ++drags; }

    std::vector<MouseButton> presses;
    int downs = 0, ups = 0, cancels = 0, cancelled_events = 0, drags = 0;
    std::function<void()> on_down_cb;
    bool throw_on_up = false;
};

class ClaimOnPressRecognizer final : public GestureRecognizer {
protected:
    void on_pointer_event(const MouseEvent& event,
                          const GestureContext&) override {
        if (event.phase == MousePhase::press)
            transition_to(GestureState::began);
    }
};

class CallbackClaimRecognizer final : public GestureRecognizer {
public:
    std::function<void()> callback;

protected:
    void on_pointer_event(const MouseEvent& event,
                          const GestureContext&) override {
        if (event.phase != MousePhase::press) return;
        transition_to(GestureState::began);
        if (callback) callback();
    }
};

class ClaimOnSecondPressRecognizer final : public GestureRecognizer {
protected:
    void on_pointer_event(const MouseEvent& event,
                          const GestureContext&) override {
        if (event.phase == MousePhase::press && ++presses_ == 2)
            transition_to(GestureState::began);
    }

private:
    int presses_ = 0;
};

/// Root + one hit-testable probe child, the shape almost every case needs.
struct Fixture {
    View root;
    ProbeView* probe = nullptr;

    Fixture() {
        root.set_bounds({0, 0, 200, 200});
        auto child = std::make_unique<ProbeView>();
        probe = child.get();
        probe->set_bounds({0, 0, 200, 200});
        root.add_child(std::move(child));
    }
};

constexpr std::uint32_t kLeftHeld = 0x0001;  // MK_LBUTTON
constexpr std::uint32_t kNoButtons = 0;

}  // namespace

// ── The capture bracket ─────────────────────────────────────────────────────

FRAMEWORK_TEST(a_press_captures_and_a_release_frees_exactly_once) {
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    CHECK(router.gesture_active());
    CHECK(host.count("capture") == 1);
    CHECK(host.capture_held);
    CHECK(probe->downs == 1);

    router.on_mouse_up({10, 10}, MouseButton::left, 0);
    CHECK(!(router.gesture_active()));
    CHECK(host.count("release") == 1);
    CHECK(!(host.capture_held));
    CHECK(probe->ups == 1);
}

FRAMEWORK_TEST(a_press_takes_keyboard_focus_before_delivering_the_down) {
    // Order matters: a widget's mouse-down handler may inspect focus, and on
    // Windows SetFocus is what makes subsequent WM_CHAR reach this window.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    std::vector<std::string> ops_at_down;
    probe->on_down_cb = [&] { ops_at_down = host.ops; };

    router.on_mouse_down({10, 10}, MouseButton::left, 0);

    CHECK(probe->downs == 1);
    CHECK(!(ops_at_down.empty()));
    CHECK(ops_at_down.front() == "focus");
}

FRAMEWORK_TEST(a_press_that_hits_nothing_captures_nothing) {
    // Reachable in production: with a design viewport the host letterboxes, so
    // window_to_root_point maps a click in the bars to a root-space point
    // outside the tree. That must not latch a capture bracket, or the next
    // release anywhere in the editor would be attributed to it.
    Fixture fx;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({-40, -40}, MouseButton::left, 0);

    CHECK(!(router.gesture_active()));
    CHECK(host.count("capture") == 0);
    CHECK(!(router.has_captured_target()));
    CHECK(fx.probe->downs == 0);
}

FRAMEWORK_TEST(a_target_removed_during_native_focus_transfer_is_not_dereferenced) {
    Fixture fx;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);
    host.on_focus = [&] {
        auto retired = fx.root.remove_child(fx.probe);
        fx.probe = nullptr;
        retired.reset();
    };

    router.on_mouse_down({10, 10}, MouseButton::left, 0);

    CHECK(!(router.gesture_active()));
    CHECK(!(router.has_captured_target()));
}

FRAMEWORK_TEST(a_stale_gesture_callback_frame_preserves_its_replacement_press) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    auto first_owned = std::make_unique<ProbeView>();
    auto* first = first_owned.get();
    first->set_bounds({0, 0, 100, 100});
    auto second_owned = std::make_unique<ProbeView>();
    auto* second = second_owned.get();
    second->set_bounds({100, 0, 100, 100});
    root.add_child(std::move(first_owned));
    root.add_child(std::move(second_owned));

    RecordingHost host(root);
    PluginInputRouter router(host);
    auto recognizer = std::make_unique<CallbackClaimRecognizer>();
    auto* recognizer_ptr = recognizer.get();
    recognizer->callback = [&] {
        recognizer_ptr->callback = {};
        router.on_mouse_down({150, 50}, MouseButton::left, 0);
    };
    first->add_gesture_recognizer(std::move(recognizer));

    router.on_mouse_down({50, 50}, MouseButton::left, 0);

    CHECK(router.gesture_active());
    CHECK(router.captured_target() == second);
    CHECK(second->downs == 1);
}

FRAMEWORK_TEST(a_right_click_routes_its_context_menu_to_the_active_overlay) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    // The claiming wrapper is small; its overflow-visible child paints over
    // a later sibling outside that wrapper because claimed overlays have their
    // own paint pass. A regular root hit-test follows tree order and resolves
    // the later sibling, while overlay-aware routing resolves the painted
    // child.
    auto overlay_owned = std::make_unique<ProbeView>();
    auto* overlay = overlay_owned.get();
    overlay->set_bounds({100, 100, 20, 20});
    overlay->set_overflow(View::Overflow::visible);
    auto popup_owned = std::make_unique<ProbeView>();
    auto* popup = popup_owned.get();
    popup->set_bounds({-80, -80, 60, 60});
    int overlay_menus = 0;
    popup->on_context_menu = [&](Point) { ++overlay_menus; };
    overlay->add_child(std::move(popup_owned));
    root.add_child(std::move(overlay_owned));
    overlay->claim_overlay();

    auto under_owned = std::make_unique<ProbeView>();
    auto* under = under_owned.get();
    under->set_bounds({0, 0, 200, 200});
    int under_menus = 0;
    under->on_context_menu = [&](Point) { ++under_menus; };
    root.add_child(std::move(under_owned));

    RecordingHost host(root);
    PluginInputRouter router(host);
    router.on_mouse_down({50, 50}, MouseButton::right, 0);

    CHECK(overlay_menus == 1);
    CHECK(under_menus == 0);
}

FRAMEWORK_TEST(an_underlay_recognizer_cannot_claim_a_routed_overlay_press) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto overlay_owned = std::make_unique<ProbeView>();
    auto* overlay = overlay_owned.get();
    overlay->set_bounds({0, 0, 200, 200});
    root.add_child(std::move(overlay_owned));
    overlay->claim_overlay();

    auto under_owned = std::make_unique<ProbeView>();
    auto* under = under_owned.get();
    under->set_bounds({0, 0, 200, 200});
    under->add_gesture_recognizer(std::make_unique<ClaimOnPressRecognizer>());
    root.add_child(std::move(under_owned));

    RecordingHost host(root);
    PluginInputRouter router(host);
    router.on_mouse_down({50, 50}, MouseButton::left, 0);

    CHECK(overlay->downs == 1);
    CHECK(under->downs == 0);
    CHECK(router.captured_target() == overlay);
}

FRAMEWORK_TEST(an_overlay_dismissal_callback_may_replace_the_pointer_bracket) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto overlay_owned = std::make_unique<ProbeView>();
    auto* overlay = overlay_owned.get();
    overlay->set_bounds({0, 0, 40, 40});
    root.add_child(std::move(overlay_owned));
    overlay->claim_overlay();

    auto target_owned = std::make_unique<ProbeView>();
    auto* replacement = target_owned.get();
    replacement->set_bounds({0, 0, 200, 200});
    replacement->add_gesture_recognizer(
        std::make_unique<ClaimOnSecondPressRecognizer>());
    root.add_child(std::move(target_owned));

    RecordingHost host(root);
    PluginInputRouter router(host);
    overlay->on_overlay_dismissed = [&] {
        router.on_mouse_down({100, 100}, MouseButton::left, 0);
    };

    router.on_mouse_down({150, 150}, MouseButton::left, 0);

    CHECK(router.gesture_active());
    CHECK(router.captured_target() == replacement);
    CHECK(replacement->downs == 1);
}

FRAMEWORK_TEST(an_open_combobox_has_priority_over_an_independent_active_overlay) {
    View root;
    root.set_bounds({0, 0, 240, 200});
    auto combo_owned = std::make_unique<ComboBox>();
    auto* combo = combo_owned.get();
    combo->set_bounds({0, 0, 140, 28});
    combo->set_items({"One", "Two", "Three"});
    combo->set_selected(0);
    root.add_child(std::move(combo_owned));
    MouseEvent open;
    open.position = {70, 14};
    open.window_position = {70, 14};
    open.button = MouseButton::left;
    open.is_down = true;
    open.phase = MousePhase::press;
    combo->on_mouse_event(open);
    CHECK(combo->is_open());

    auto overlay_owned = std::make_unique<ProbeView>();
    auto* overlay = overlay_owned.get();
    overlay->set_bounds({180, 150, 20, 20});
    int dismissals = 0;
    overlay->on_overlay_dismissed = [&] { ++dismissals; };
    root.add_child(std::move(overlay_owned));
    overlay->claim_overlay();

    RecordingHost host(root);
    PluginInputRouter router(host);
    router.on_mouse_down({70, 54}, MouseButton::left, 0);

    CHECK(combo->selected() == 1);
    CHECK(!(combo->is_open()));
    CHECK(root.existing_interaction()->active_overlay == overlay);
    CHECK(dismissals == 0);
}

FRAMEWORK_TEST(a_second_button_closes_the_first_bracket_rather_than_overwriting_it) {
    // Chorded buttons: this host owns ONE capture bracket. The first target
    // must receive its release, not be silently dropped.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    CHECK(probe->downs == 1);
    const int cancels_before = probe->cancels;

    router.on_mouse_down({12, 12}, MouseButton::right, 0);

    // The left bracket was cancelled, and the
    // right one is now the live gesture.
    CHECK(probe->cancels == cancels_before + 1);
    CHECK(probe->cancelled_events == 1);
    CHECK(router.gesture_active());
    CHECK(router.gesture_button() == MouseButton::right);
}

FRAMEWORK_TEST(a_release_for_a_button_that_is_not_the_captured_one_is_ignored) {
    // A right-button up while the LEFT button owns the bracket must not tear
    // down the left drag, the user is still holding it.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    CHECK(router.gesture_active());

    router.on_mouse_up({10, 10}, MouseButton::right, 0);

    CHECK(router.gesture_active());
    CHECK(router.gesture_button() == MouseButton::left);
    CHECK(probe->ups == 0);
    CHECK(host.count("release") == 0);
}

FRAMEWORK_TEST(a_throwing_release_callback_still_frees_capture_and_finishes_terminal) {
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    CHECK(host.capture_held);
    probe->throw_on_up = true;

    router.on_mouse_up({10, 10}, MouseButton::left, 0);

    CHECK(probe->ups == 1);
    CHECK(host.count("release") == 1);
    CHECK(!host.capture_held);
    CHECK(!router.gesture_active());

    // The session must be reusable: a leaked terminal phase would refuse
    // the next press.
    probe->throw_on_up = false;
    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    CHECK(router.gesture_active());
    CHECK(host.capture_held);
}

// ── Re-entrancy: Windows delivers messages from inside our own calls ────────

FRAMEWORK_TEST(a_gesture_superseded_from_inside_setcapture_does_not_resume) {
    // THE generation-guard case. SetCapture synchronously delivers messages, so
    // a NEW press can begin while the outer one is still mid-flight. Once that
    // happens the outer frame is stale: if it kept going it would deliver its
    // press a second time and re-capture for a bracket that no longer exists,
    // stamping the old button's result onto the new session.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    bool reentered = false;
    host.on_capture = [&] {
        if (reentered) return;
        reentered = true;
        router.on_mouse_down({50, 50}, MouseButton::right, 0);
    };

    router.on_mouse_down({10, 10}, MouseButton::left, 0);

    CHECK(reentered);
    // The inner bracket is the live one...
    CHECK(router.gesture_active());
    CHECK(router.gesture_button() == MouseButton::right);
    // ...and the outer frame stopped rather than delivering its press after
    // being superseded. Exactly one press reached the widget, the inner one.
    CHECK(probe->presses.size() == 1);
    CHECK(probe->presses.front() == MouseButton::right);
    CHECK(host.count("capture") == 2);  // one per press
}

FRAMEWORK_TEST(a_gesture_cancelled_from_inside_setcapture_delivers_no_press) {
    // WM_CAPTURECHANGED can arrive from inside our own SetCapture. The bracket
    // dies before the press is delivered, so the widget must never see it.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    bool reentered = false;
    host.on_capture = [&] {
        if (reentered) return;
        reentered = true;
        router.on_capture_lost();
    };

    router.on_mouse_down({10, 10}, MouseButton::left, 0);

    CHECK(reentered);
    CHECK(!(router.gesture_active()));
    CHECK(probe->downs == 0);
    CHECK(!(router.has_captured_target()));
}

FRAMEWORK_TEST(capture_lost_mid_drag_ends_the_gesture_and_balances_the_target) {
    // Alt+Tab, a host modal dialog, or another HWND taking capture. Without
    // this the widget stays latched in a drag until the editor is reopened.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    router.on_mouse_move({20, 20}, kLeftHeld, 0);
    CHECK(probe->drags == 1);

    router.on_capture_lost();

    CHECK(!(router.gesture_active()));
    CHECK(probe->cancels == 1);  // cancelled, not abandoned
    CHECK(probe->cancelled_events == 1);
    CHECK(!(router.has_captured_target()));
}

FRAMEWORK_TEST(a_target_retired_between_pointer_messages_is_not_dereferenced) {
    Fixture fx;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    CHECK(router.gesture_active());
    auto retired = fx.root.remove_child(fx.probe);
    fx.probe = nullptr;
    retired.reset();

    router.on_mouse_move({20, 20}, kLeftHeld, 0);
    router.on_mouse_up({20, 20}, MouseButton::left, 0);

    CHECK(!(router.gesture_active()));
    CHECK(!(router.has_captured_target()));
    CHECK(host.count("release") == 1);
}

FRAMEWORK_TEST(a_button_released_outside_the_window_ends_the_drag_on_the_next_move) {
    // The button-up can be delivered to a different window entirely. The move
    // message's MK_* mask is the only evidence we get.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    router.on_mouse_move({20, 20}, kLeftHeld, 0);
    CHECK(router.gesture_active());

    router.on_mouse_move({30, 30}, kNoButtons, 0);

    CHECK(!(router.gesture_active()));
    CHECK(probe->cancels == 1);
    CHECK(probe->cancelled_events == 1);
    CHECK(host.count("release") == 1);
}

// ── Hover and leave tracking ────────────────────────────────────────────────

FRAMEWORK_TEST(leave_tracking_is_armed_once_and_re_armed_after_a_leave) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    RecordingHost host(root);
    PluginInputRouter router(host);

    router.on_mouse_move({10, 10}, kNoButtons, 0);
    router.on_mouse_move({11, 11}, kNoButtons, 0);
    CHECK(host.count("track-leave") == 1);  // not re-armed every move
    CHECK(router.tracking_mouse_leave());

    router.on_mouse_leave();
    CHECK(!(router.tracking_mouse_leave()));

    router.on_mouse_move({12, 12}, kNoButtons, 0);
    CHECK(host.count("track-leave") == 2);
}

FRAMEWORK_TEST(failed_leave_tracking_is_retried_rather_than_assumed) {
    // TrackMouseEvent can fail. Treating a failure as success would leave the
    // hover state stuck on whatever widget the pointer left.
    View root;
    root.set_bounds({0, 0, 200, 200});
    RecordingHost host(root);
    host.leave_tracking_succeeds = false;
    PluginInputRouter router(host);

    router.on_mouse_move({10, 10}, kNoButtons, 0);
    router.on_mouse_move({11, 11}, kNoButtons, 0);

    CHECK(host.count("track-leave") == 2);
    CHECK(!(router.tracking_mouse_leave()));
}

FRAMEWORK_TEST(a_leave_during_a_captured_drag_does_not_clear_hover) {
    // Capture deliberately keeps the drag alive outside the HWND; clearing
    // hover here would make a knob drag flicker when the pointer exits.
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    // Establish hover, then start a drag and leave the window.
    router.on_mouse_move({10, 10}, kNoButtons, 0);
    CHECK(probe->is_hovered());
    router.on_mouse_down({10, 10}, MouseButton::left, 0);

    router.on_mouse_leave();

    CHECK(router.gesture_active());
    // Hover survives: clearing it here is what makes a knob flicker to its
    // un-hovered look the moment the pointer crosses the editor edge mid-drag.
    CHECK(probe->is_hovered());
}

// ── Text input: surrogate pairing ───────────────────────────────────────────

FRAMEWORK_TEST(utf16_code_point_to_utf8_encodes_each_range) {
    CHECK(utf16_code_point_to_utf8(u'A', 0) == "A");
    // Numeric code points keep this independent of MSVC's source codepage.
    CHECK(utf16_code_point_to_utf8(char16_t{0x00e9}, 0) == "\xc3\xa9");
    CHECK(utf16_code_point_to_utf8(char16_t{0x4e2d}, 0) == "\xe4\xb8\xad");
    // U+1F600 GRINNING FACE, the case that needs both halves.
    CHECK(utf16_code_point_to_utf8(0xD83D, 0xDE00) == "\xf0\x9f\x98\x80");
}

FRAMEWORK_TEST(an_unpaired_surrogate_never_reaches_the_text_channel) {
    // Emitting one would put invalid UTF-8 into a TextEditor's buffer.
    CHECK(utf16_code_point_to_utf8(0xD83D, 0).empty());   // lone high
    CHECK(utf16_code_point_to_utf8(0xDE00, 0).empty());   // lone low
    CHECK(utf16_code_point_to_utf8(0xD83D, u'A').empty());  // bad pair
}

FRAMEWORK_TEST(a_surrogate_pair_arrives_as_one_code_point) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto owned = std::make_unique<TextEditor>();
    auto* editor = owned.get();
    editor->set_bounds({0, 0, 100, 30});
    root.add_child(std::move(owned));
    RecordingHost host(root);
    PluginInputRouter router(host);
    CHECK(transfer_input_focus(root, editor));

    CHECK(router.on_text_unit(0xD83D));
    CHECK(router.has_pending_high_surrogate());
    CHECK(editor->text().empty());  // nothing emitted from half a pair

    CHECK(router.on_text_unit(0xDE00));
    CHECK(!(router.has_pending_high_surrogate()));
    CHECK(editor->text() == "\xf0\x9f\x98\x80");
}

FRAMEWORK_TEST(control_code_units_are_swallowed_not_inserted) {
    // WM_CHAR repeats Backspace/Tab/Return/Escape as C0 units; they are already
    // delivered as KeyEvents, so inserting them would double-handle them.
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto owned = std::make_unique<TextEditor>();
    auto* editor = owned.get();
    editor->set_bounds({0, 0, 100, 30});
    root.add_child(std::move(owned));
    RecordingHost host(root);
    PluginInputRouter router(host);
    CHECK(transfer_input_focus(root, editor));

    CHECK(router.on_text_unit(u'\b'));
    CHECK(router.on_text_unit(u'\r'));
    CHECK(router.on_text_unit(0x1B));
    CHECK(editor->text().empty());
}

FRAMEWORK_TEST(losing_focus_drops_a_half_typed_surrogate_pair) {
    // The low half cannot arrive from another window's keystrokes; keeping the
    // high half would pair it with whatever is typed after focus returns.
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto owned = std::make_unique<TextEditor>();
    auto* editor = owned.get();
    editor->set_bounds({0, 0, 100, 30});
    root.add_child(std::move(owned));
    RecordingHost host(root);
    PluginInputRouter router(host);
    CHECK(transfer_input_focus(root, editor));

    CHECK(router.on_text_unit(0xD83D));
    CHECK(router.has_pending_high_surrogate());

    router.on_focus_changed(false);
    CHECK(!(router.has_pending_high_surrogate()));
}

FRAMEWORK_TEST(text_with_nothing_focused_is_not_consumed) {
    // A false return lets the host give the message default processing rather
    // than silently eating a keystroke the editor had no use for.
    View root;
    root.set_bounds({0, 0, 200, 200});
    RecordingHost host(root);
    PluginInputRouter router(host);

    CHECK(!(router.on_text_unit(u'a')));
}

// ── Keys ────────────────────────────────────────────────────────────────────

FRAMEWORK_TEST(an_unknown_virtual_key_is_never_dispatched) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto owned = std::make_unique<TextEditor>();
    auto* editor = owned.get();
    editor->set_bounds({0, 0, 100, 30});
    root.add_child(std::move(owned));
    RecordingHost host(root);
    PluginInputRouter router(host);
    CHECK(transfer_input_focus(root, editor));

    CHECK(!(router.on_key(KeyCode::unknown, 0, true, false)));
}

FRAMEWORK_TEST(keys_with_nothing_focused_are_not_consumed) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    RecordingHost host(root);
    PluginInputRouter router(host);

    CHECK(!(router.on_key(KeyCode::left, 0, true, false)));
}

FRAMEWORK_TEST(an_open_combo_consumes_only_the_bounded_navigation_key_set) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto owned = std::make_unique<ComboBox>();
    auto* combo = owned.get();
    combo->set_bounds({0, 0, 120, 24});
    combo->set_items({"A", "B", "C"});
    root.add_child(std::move(owned));
    RecordingHost host(root);
    PluginInputRouter router(host);

    KeyEvent open{.key = KeyCode::enter, .is_down = true};
    CHECK(combo->on_key_event(open));
    CHECK(focused_input_under_root(root) == combo);

    CHECK(!(router.on_key(KeyCode::space, 0, true, false)));
    CHECK(!(router.on_key(KeyCode::down, kModCtrl, true, false)));
    CHECK(combo->hovered_index() == 0);
    CHECK(router.on_key(KeyCode::end_, 0, true, false));
    CHECK(combo->hovered_index() == 2);
    CHECK(router.on_key(KeyCode::enter, 0, true, false));
    CHECK(combo->selected() == 2);
    CHECK(!(combo->is_open()));
    CHECK(focused_input_under_root(root) == nullptr);
}

// ── Escape dismissal ────────────────────────────────────────────────────────
//
// A plugin editor hands the keyboard back to the DAW whenever nothing in its
// tree holds focus, the ordinary state while a `<View overlay>` popover is
// open. Escape therefore has to run BEFORE the focus gate, or it can never
// run at all, which is why such a popover had no keyboard dismissal in a DAW.

FRAMEWORK_TEST(escape_dismisses_a_claimed_overlay_with_nothing_focused) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto owned = std::make_unique<ProbeView>();
    auto* popover = owned.get();
    popover->set_bounds({20, 20, 100, 60});
    root.add_child(std::move(owned));
    popover->claim_overlay();

    int dismissed = 0;
    popover->on_overlay_dismissed = [&] { ++dismissed; };

    RecordingHost host(root);
    PluginInputRouter router(host);
    CHECK(focused_input_under_root(root) == nullptr);

    CHECK(router.on_key(KeyCode::escape, 0, true, false));
    CHECK(dismissed == 1);
    CHECK(root.interaction().active_overlay == nullptr);
    CHECK(host.repaints > 0);
}

FRAMEWORK_TEST(escape_with_nothing_open_is_still_handed_back_to_the_host) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto owned = std::make_unique<ProbeView>();
    owned->set_bounds({20, 20, 100, 60});
    root.add_child(std::move(owned));
    RecordingHost host(root);
    PluginInputRouter router(host);

    CHECK(!(router.on_key(KeyCode::escape, 0, true, false)));
}

FRAMEWORK_TEST(escape_closes_an_open_dropdown_before_the_overlay_behind_it) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    auto combo_owned = std::make_unique<ComboBox>();
    auto* combo = combo_owned.get();
    combo->set_bounds({0, 0, 120, 24});
    combo->set_items({"A", "B", "C"});
    root.add_child(std::move(combo_owned));

    auto over_owned = std::make_unique<ProbeView>();
    auto* popover = over_owned.get();
    popover->set_bounds({20, 120, 100, 60});
    root.add_child(std::move(over_owned));
    popover->claim_overlay();

    RecordingHost host(root);
    PluginInputRouter router(host);

    KeyEvent open{.key = KeyCode::enter, .is_down = true};
    CHECK(combo->on_key_event(open));
    CHECK(combo->is_open());

    CHECK(router.on_key(KeyCode::escape, 0, true, false));
    CHECK(!(combo->is_open()));
    CHECK(root.interaction().active_overlay == popover);

    CHECK(router.on_key(KeyCode::escape, 0, true, false));
    CHECK(root.interaction().active_overlay == nullptr);
}

// ── Teardown ────────────────────────────────────────────────────────────────

FRAMEWORK_TEST(cancelling_with_no_live_gesture_is_a_no_op) {
    // detach() calls this unconditionally, so a quiet editor must not emit a
    // spurious release or repaint.
    View root;
    root.set_bounds({0, 0, 200, 200});
    RecordingHost host(root);
    PluginInputRouter router(host);

    router.cancel_gesture();

    CHECK(host.ops.empty());
    CHECK(host.repaints == 0);
}

FRAMEWORK_TEST(cancelling_a_live_gesture_releases_capture_and_balances_the_target) {
    Fixture fx;
    auto* probe = fx.probe;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    router.cancel_gesture();

    CHECK(!(router.gesture_active()));
    CHECK(probe->cancels == 1);
    CHECK(probe->cancelled_events == 1);
    CHECK(host.count("release") == 1);
    CHECK(!(host.capture_held));
}

FRAMEWORK_TEST(cancelling_twice_does_not_double_release_capture) {
    Fixture fx;
    RecordingHost host(fx.root);
    PluginInputRouter router(host);

    router.on_mouse_down({10, 10}, MouseButton::left, 0);
    router.cancel_gesture();
    router.cancel_gesture();

    CHECK(host.count("release") == 1);
}

// ── Open dropdown routing ───────────────────────────────────────────────────

FRAMEWORK_TEST(a_press_inside_an_open_dropdown_reaches_only_an_enabled_combo) {
    auto run = [](bool enabled) {
        View root;
        root.set_bounds({0, 0, 200, 100});
        auto owned = std::make_unique<ComboBox>();
        auto* combo = owned.get();
        combo->set_bounds({0, 0, 120, 24});
        combo->set_items({"A", "B", "C", "D"});
        root.add_child(std::move(owned));

        MouseEvent open_click;
        open_click.position = {60, 12};
        open_click.is_down = true;
        combo->on_mouse_event(open_click);
        CHECK(combo->is_open());
        combo->set_enabled(enabled);

        float x = 0, y = 0, w = 0, h = 0;
        CHECK(combo->dropdown_window_rect(x, y, w, h));
        RecordingHost host(root);
        PluginInputRouter router(host);
        router.on_mouse_down({x + w * 0.5f, y + 36.0f}, MouseButton::left, 0);
        router.on_mouse_up({x + w * 0.5f, y + 36.0f}, MouseButton::left, 0);
        return combo->selected();
    };
    // Control: an enabled combo takes the press and selects the row.
    CHECK(run(true) > 0);
    // A disabled one takes nothing, so the selection stays at the default.
    CHECK(run(false) <= 0);
}

// ── Input-method composition ─────────────────────────────────────────────────

struct ComposeRig {
    View root;
    TextEditor* field = nullptr;
    TextEditor* other = nullptr;
    win_input::Composition composition;
    bool open = true;

    ComposeRig() {
        root.set_bounds({0, 0, 240, 100});
        const auto add = [&](float y) {
            auto owned = std::make_unique<TextEditor>();
            auto* raw = owned.get();
            raw->set_bounds({0, y, 200, 30});
            root.add_child(std::move(owned));
            return raw;
        };
        field = add(0);
        other = add(40);
        field->claim_input_focus();
    }
    bool send(win_input::CompositionUpdate update) {
        return composition.update(root, update, [this] { return open; });
    }
    bool compose(std::string text, int cursor) { return send({std::nullopt, std::move(text), cursor}); }
    bool commit(std::string text) { return send({std::move(text), std::nullopt, 0}); }
    bool end() { return composition.end(root, [this] { return open; }); }
};

FRAMEWORK_TEST(a_composition_is_shown_and_its_commit_is_inserted_once) {
    ComposeRig rig;
    rig.field->set_text("a");
    rig.field->set_caret_pos(1);
    CHECK(rig.composition.start(rig.root));
    CHECK(rig.compose("caf\xC3\xA9", 4));
    CHECK(rig.field->has_marked_text());
    CHECK(rig.field->text() == "acaf\xC3\xA9");
    // The cursor is counted in UTF-16 units, the field's caret in bytes.
    CHECK(rig.field->caret_pos() == 6);
    CHECK(rig.commit("\xE6\x97\xA5"));
    CHECK(!rig.field->has_marked_text());
    CHECK(rig.field->text() == "a\xE6\x97\xA5");
    CHECK(rig.end());
    CHECK(rig.field->text() == "a\xE6\x97\xA5");
}

FRAMEWORK_TEST(one_message_may_commit_text_and_go_on_composing) {
    ComposeRig rig;
    CHECK(rig.composition.start(rig.root));
    CHECK(rig.compose("x", 1));
    CHECK(rig.send({"A", "b", 1}));
    CHECK(rig.field->text() == "Ab");
    CHECK(rig.field->has_marked_text());
}

FRAMEWORK_TEST(a_message_about_the_cursor_or_a_clause_is_no_cancel) {
    using namespace win_input;
    const auto is = [](std::uint32_t flags, bool committed, bool composing, bool cancelled) {
        const auto strings = composition_strings(flags);
        return strings.committed == committed && strings.composing == composing &&
               strings.cancelled == cancelled;
    };
    CHECK(is(0, false, false, true));
    CHECK(is(kGcsCursorPos, false, true, false));
    CHECK(is(kGcsCompAttr, false, true, false));
    CHECK(is(kGcsCompClause, false, true, false));
    CHECK(is(kGcsCompStr | kGcsCursorPos, false, true, false));
    CHECK(is(kGcsResultStr, true, false, false));
    CHECK(is(kGcsResultStr | kGcsCompStr, true, true, false));
}

FRAMEWORK_TEST(a_cancelled_composition_leaves_the_text_as_it_was) {
    ComposeRig rig;
    rig.field->set_text("kept");
    CHECK(rig.composition.start(rig.root));
    CHECK(rig.compose("draft", 5));
    CHECK(rig.end());
    CHECK(rig.field->text() == "kept");
    CHECK(!rig.composition.active());

    CHECK(rig.composition.start(rig.root));
    CHECK(rig.compose("draft", 5));
    CHECK(rig.compose("", 0));
    CHECK(rig.field->text() == "kept");
}

FRAMEWORK_TEST(a_commit_the_field_refuses_leaves_nothing_behind) {
    ComposeRig rig;
    CHECK(rig.composition.start(rig.root));
    CHECK(rig.compose("abc", 3));
    rig.field->input_filter = [](std::string_view) { return std::string(); };
    CHECK(rig.commit("abc"));
    CHECK(rig.field->text().empty());
    CHECK(!rig.field->has_marked_text());
}

FRAMEWORK_TEST(leaving_the_field_keeps_the_composed_text_there) {
    ComposeRig rig;
    CHECK(rig.composition.start(rig.root));
    CHECK(rig.compose("draft", 5));
    CHECK(!rig.composition.lost_field(rig.root));
    rig.other->claim_input_focus();
    CHECK(rig.composition.lost_field(rig.root));
    rig.composition.keep_text(rig.root);
    CHECK(rig.field->text() == "draft");
    CHECK(!rig.field->has_marked_text());
    CHECK(rig.other->text().empty());
    CHECK(!rig.composition.active());
}

FRAMEWORK_TEST(only_a_focused_text_field_takes_a_composition) {
    struct Plain : View {
        bool accepts_text_input() const override { return true; }
    };
    ComposeRig rig;
    rig.field->set_enabled(false);
    CHECK(!rig.composition.start(rig.root));
    auto owned = std::make_unique<Plain>();
    auto* plain = owned.get();
    rig.root.add_child(std::move(owned));
    plain->claim_input_focus();
    CHECK(!rig.composition.start(rig.root));
    plain->release_input_focus();
    CHECK(!rig.composition.start(rig.root));
}

FRAMEWORK_TEST(a_commit_may_remove_the_field_or_close_the_editor) {
    {
        ComposeRig rig;
        CHECK(rig.composition.start(rig.root));
        CHECK(rig.compose("x", 1));
        std::unique_ptr<View> removed;
        rig.field->on_change = [&](const std::string&) {
            if (!removed) removed = rig.root.remove_child(rig.field);
        };
        CHECK(rig.send({"A", "b", 1}));
        CHECK(removed != nullptr);
        CHECK(rig.field->text() == "A");
    }
    ComposeRig rig;
    CHECK(rig.composition.start(rig.root));
    CHECK(rig.compose("x", 1));
    rig.field->on_change = [&](const std::string&) { rig.open = false; };
    CHECK(!rig.send({"A", "b", 1}));
    CHECK(rig.field->text() == "A");
}

// One thread's message queue for five seconds: `editors` that each work `work`
// ms per frame, on a display that refreshes every `period` ms, and a mouse that
// moves every 8 ms. Posted messages go first, then input, then timers.
struct QueueRun {
    double longest_input_wait = 0;
    int fewest_frames = 0;
};
QueueRun run_queue(int editors, double work, double period, bool watch_others) {
    using std::chrono::duration_cast;
    using Clock = win_input::FrameYield::Clock;
    const auto ms = [](double value) {
        return duration_cast<Clock::duration>(std::chrono::duration<double, std::milli>(value));
    };
    struct Editor {
        win_input::FrameYield yield;
        double posts_at = 0, timer_at = -1;
        int frames = 0;
    };
    std::vector<Editor> all(static_cast<size_t>(editors));
    const auto next_refresh = [&](double now) { return (std::floor(now / period) + 1) * period; };
    QueueRun result;
    double now = 0, input_since = 0;
    while (now < 5000) {
        Editor* next = nullptr;
        for (auto& e : all)
            if (e.timer_at < 0 && e.posts_at <= now && (!next || e.posts_at < next->posts_at))
                next = &e;
        if (next) {
            const bool others = watch_others && input_since <= now;
            if (next->yield.yields(Clock::time_point(ms(now)), ms(now - next->posts_at), others)) {
                next->timer_at = now + 15.6;
                continue;
            }
        } else if (input_since <= now) {
            result.longest_input_wait = std::max(result.longest_input_wait, now - input_since);
            now += 0.05;
            input_since = std::max(input_since + 8, now);
            continue;
        } else {
            for (auto& e : all)
                if (e.timer_at >= 0 && e.timer_at <= now && (!next || e.timer_at < next->timer_at))
                    next = &e;
        }
        if (!next) {
            now += 0.05;
            continue;
        }
        now += work;
        ++next->frames;
        next->timer_at = -1;
        next->posts_at = next_refresh(now);
    }
    if (input_since < now)
        result.longest_input_wait = std::max(result.longest_input_wait, now - input_since);
    result.fewest_frames = all.front().frames;
    for (const auto& e : all) result.fewest_frames = std::min(result.fewest_frames, e.frames);
    return result;
}

FRAMEWORK_TEST(busy_editors_leave_the_application_its_input) {
    struct Load { int editors; double work, hz; };
    bool starved_without_the_rule = false;
    for (const Load load : {Load{4, 2.4, 144}, Load{4, 3.0, 120}, Load{5, 2.0, 144},
                            Load{2, 7.0, 144}, Load{10, 5.0, 60}, Load{1, 2.0, 144}}) {
        const QueueRun run = run_queue(load.editors, load.work, 1000 / load.hz, true);
        std::printf("%d editors, %.1f ms, %.0f Hz: input waited %.1f ms at most, %d frames in 5 s\n",
                    load.editors, load.work, load.hz, run.longest_input_wait, run.fewest_frames);
        CHECK(run.longest_input_wait < 80);
        CHECK(run.fewest_frames >= 25);  // every editor still runs
        if (run_queue(load.editors, load.work, 1000 / load.hz, false).longest_input_wait > 1000)
            starved_without_the_rule = true;
    }
    // The queue is one in which waiting too long alone is not enough.
    CHECK(starved_without_the_rule);
}

FRAMEWORK_TEST(a_frame_yields_only_after_others_waited_for_a_while) {
    using namespace std::chrono_literals;
    win_input::FrameYield rule;
    const win_input::FrameYield::Clock::time_point start{};
    CHECK(!rule.yields(start, 0ms, true));
    CHECK(!rule.yields(start + 20ms, 0ms, true));
    CHECK(!rule.yields(start + 25ms, 0ms, false));  // they had their turn
    CHECK(!rule.yields(start + 40ms, 0ms, true));
    CHECK(rule.yields(start + 70ms, 0ms, true));
    CHECK(!rule.yields(start + 77ms, 0ms, true));  // counts from the start again
    CHECK(rule.yields(start + 80ms, 11ms, false));
}

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
