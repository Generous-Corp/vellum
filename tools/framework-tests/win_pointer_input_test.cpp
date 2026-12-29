// Windows plug-in editor host: pointer-mapping and surface-lifecycle logic.
//
// Covers the decisions factored out of
// win/src/plugin_view_host_win.cpp into
// vellum/view/platform/win_pointer_input.hpp. These run on EVERY platform on
// purpose: the required Vellum CI gate is macOS, so a _WIN32-gated test of the
// Windows host would never actually execute.
//
// The bugs these pin down were all live at once, the Windows plug-in wndproc
// had no mouse-button routing at all (knobs could not be turned in REAPER),
// and the Dawn presentation surface was created against the hidden WS_POPUP
// HWND that exists before the DAW reparents the editor (black editor until an
// unrelated host repaint).

#include "framework_test.hpp"
#include <vellum/view/platform/win_pointer_input.hpp>
#include <vellum/view/platform/win_surface_lifecycle.hpp>

#include <cstdint>

using namespace vellum::view;
using namespace vellum::view::win_input;

namespace {

// Build an LPARAM the way Windows packs a mouse message: signed 16-bit x in
// the low word, signed 16-bit y in the high word.
constexpr uint32_t pack_lparam(int16_t x, int16_t y) {
    return (static_cast<uint32_t>(static_cast<uint16_t>(y)) << 16) |
           static_cast<uint32_t>(static_cast<uint16_t>(x));
}

}  // namespace

FRAMEWORK_TEST(windows_mouse_lparam_unpacks_positive_client_coordinates) {
    const uint32_t lp = pack_lparam(268, 115);
    CHECK(lparam_x(lp) == 268);
    CHECK(lparam_y(lp) == 115);
}

FRAMEWORK_TEST(windows_mouse_lparam_unpacks_negative_coordinates_as_signed) {
    // The regression that matters for knobs: during a CAPTURED drag the
    // pointer can leave the editor past its left/top edge and Windows reports
    // negative client coordinates. Read as unsigned these become ~65500 and a
    // knob slams to the opposite end of its range instead of tracking.
    const uint32_t lp = pack_lparam(-12, -40);
    CHECK(lparam_x(lp) == -12);
    CHECK(lparam_y(lp) == -40);

    const Point p = lparam_to_logical_point(lp, 1.0f);
    CHECK(p.x < 0.0f);
    CHECK(p.y < 0.0f);
    CHECK(p.x == -12.0f);
    CHECK(p.y == -40.0f);
}

FRAMEWORK_TEST(windows_mouse_coordinates_convert_physical_pixels_to_logical_units) {
    // Window messages report PHYSICAL device pixels; the view tree is logical.
    const uint32_t lp = pack_lparam(300, 150);

    const Point at_1x = lparam_to_logical_point(lp, 1.0f);
    CHECK(at_1x.x == 300.0f);
    CHECK(at_1x.y == 150.0f);

    const Point at_2x = lparam_to_logical_point(lp, 2.0f);
    CHECK(at_2x.x == 150.0f);
    CHECK(at_2x.y == 75.0f);

    const Point at_1_5x = lparam_to_logical_point(lp, 1.5f);
    CHECK(at_1_5x.x == 200.0f);
    CHECK(at_1_5x.y == 100.0f);
}

FRAMEWORK_TEST(windows_mouse_coordinates_fall_back_to_unity_for_a_bad_scale) {
    const uint32_t lp = pack_lparam(64, 32);
    for (float bad : {0.0f, -1.0f, -0.5f}) {
        const Point p = lparam_to_logical_point(lp, bad);
        CHECK(p.x == 64.0f);
        CHECK(p.y == 32.0f);
    }
}

FRAMEWORK_TEST(windows_mouse_modifiers_map_the_wparam_key_state_bits) {
    CHECK(mouse_modifiers(0, false, false) == kModNone);
    CHECK((mouse_modifiers(kMkShift, false, false) & kModShift) != 0);
    CHECK((mouse_modifiers(kMkControl, false, false) & kModCtrl) != 0);

    // The left-button bit is not a modifier, a plain drag must report none.
    CHECK(mouse_modifiers(kMkLButton, false, false) == kModNone);
}

FRAMEWORK_TEST(windows_mouse_modifiers_take_alt_and_meta_from_keyboard_state) {
    // Windows does not pack Alt or the Windows key into the mouse WPARAM, so
    // the host samples GetKeyState and passes them in.
    CHECK((mouse_modifiers(0, true, false) & kModAlt) != 0);
    CHECK((mouse_modifiers(0, false, true) & kModMeta) != 0);
    CHECK((mouse_modifiers(0, true, false) & kModMeta) == 0);
    CHECK((mouse_modifiers(0, false, true) & kModAlt) == 0);

    const uint16_t all = mouse_modifiers(kMkShift | kMkControl, true, true);
    CHECK((all & kModShift) != 0);
    CHECK((all & kModCtrl) != 0);
    CHECK((all & kModAlt) != 0);
    CHECK((all & kModMeta) != 0);
}

FRAMEWORK_TEST(windows_drag_continues_only_while_the_left_button_is_held) {
    CHECK(drag_continues(kMkLButton));
    CHECK(drag_continues(kMkLButton | kMkShift));
    // Plain hover, and post-release moves that mouse capture still delivers.
    CHECK(!(drag_continues(0)));
    CHECK(!(drag_continues(kMkShift)));
    CHECK(!(drag_continues(kMkRButton)));
}

FRAMEWORK_TEST(windows_button_messages_and_capture_masks_preserve_button_identity) {
    CHECK(mouse_button_from_message(kWmLButtonDown) == MouseButton::left);
    CHECK(mouse_button_from_message(kWmRButtonUp) == MouseButton::right);
    CHECK(mouse_button_from_message(kWmMButtonDown) == MouseButton::middle);
    CHECK(mouse_button_from_message(0) == MouseButton::none);

    CHECK(drag_continues(kMkRButton, MouseButton::right));
    CHECK(!(drag_continues(kMkLButton, MouseButton::right)));
    CHECK(drag_continues(kMkMButton | kMkShift, MouseButton::middle));
}

FRAMEWORK_TEST(windows_capture_loss_terminalizes_an_unclaimed_gesture_candidate) {
    PointerSession session;
    CHECK(session.begin(MouseButton::left));
    CHECK(session.phase() == PointerSession::Phase::gesture_candidate);

    const auto terminal = session.terminalize();
    CHECK(terminal.owns_terminal);
    CHECK(terminal.cancel_gesture);
    CHECK(!(terminal.was_claimed));
    CHECK(terminal.button == MouseButton::left);
    CHECK(session.phase() == PointerSession::Phase::terminal);

    session.finish_terminal(terminal);
    CHECK(!(session.active()));
}

FRAMEWORK_TEST(windows_gesture_claim_is_reentrancy_visible_before_handoff_callbacks) {
    PointerSession session;
    CHECK(session.begin(MouseButton::left));
    session.mark_claimed();  // host publishes this before raw release callbacks

    CHECK(session.claimed());
    const auto nested_cancel = session.terminalize();
    CHECK(nested_cancel.cancel_gesture);
    CHECK(nested_cancel.was_claimed);
    CHECK(session.phase() == PointerSession::Phase::terminal);
}

FRAMEWORK_TEST(windows_continuation_eligibility_is_bound_to_one_pointer_generation) {
    PointerSession session;
    CHECK(session.begin(MouseButton::left));
    const uint64_t original = session.generation();

    session.mark_claimed();
    CHECK(session.accepts(original, MouseButton::left));

    const auto terminal = session.terminalize();
    CHECK(!(session.accepts(original, MouseButton::left)));
    session.finish_terminal(terminal);
    CHECK(session.begin(MouseButton::left));

    // A later same-button bracket must not authorize capture or other writes
    // by the stale caller frame.
    CHECK(!(session.accepts(original, MouseButton::left)));
    CHECK(session.accepts(session.generation(), MouseButton::left));
}

FRAMEWORK_TEST(windows_terminal_session_rejects_a_nested_button_down) {
    PointerSession session;
    CHECK(session.begin(MouseButton::left));
    const auto terminal = session.terminalize();
    CHECK(session.phase() == PointerSession::Phase::terminal);

    CHECK(!(session.begin(MouseButton::right)));
    CHECK(session.generation() == terminal.generation);
    CHECK(session.button() == MouseButton::left);

    session.finish_terminal(terminal);
    CHECK(session.begin(MouseButton::right));
}

FRAMEWORK_TEST(windows_terminal_cancellation_dispatch_is_idempotent) {
    PointerSession session;
    CHECK(session.begin(MouseButton::left));
    session.mark_claimed();

    const auto first = session.terminalize();
    const auto nested = session.terminalize();
    CHECK(first.owns_terminal);
    CHECK(first.cancel_gesture);
    CHECK(first.was_claimed);
    CHECK(!(nested.cancel_gesture));
    CHECK(!(nested.owns_terminal));
    CHECK(nested.was_claimed);
    CHECK(nested.generation == first.generation);
    session.finish_terminal(nested);
    CHECK(session.phase() == PointerSession::Phase::terminal);
}

FRAMEWORK_TEST(windows_button_chord_cannot_overwrite_an_open_capture_bracket) {
    PointerSession session;
    CHECK(session.begin(MouseButton::left));
    CHECK(!(session.begin(MouseButton::right)));
    CHECK(session.button() == MouseButton::left);

    const auto left = session.terminalize();
    session.finish_terminal(left);
    CHECK(session.begin(MouseButton::right));
    CHECK(session.button() == MouseButton::right);
    CHECK(session.phase() == PointerSession::Phase::raw);
}

FRAMEWORK_TEST(windows_stale_terminal_cleanup_cannot_erase_a_reentrant_session) {
    PointerSession session;
    CHECK(session.begin(MouseButton::left));
    const auto first = session.terminalize();
    session.finish_terminal(first);
    CHECK(session.begin(MouseButton::middle));

    // An outer callback frame finishing generation 1 after nested generation 2
    // began must leave the nested bracket intact.
    session.finish_terminal(first);
    CHECK(session.active());
    CHECK(session.button() == MouseButton::middle);
}

FRAMEWORK_TEST(windows_wheel_deltas_use_vellum_axis_conventions) {
    const auto pack_wheel = [](int16_t delta) {
        return static_cast<uint32_t>(static_cast<uint16_t>(delta)) << 16;
    };
    CHECK(wheel_steps(pack_wheel(120), false) == -1.0f);
    CHECK(wheel_steps(pack_wheel(-240), false) == 2.0f);
    CHECK(wheel_steps(pack_wheel(120), true) == 1.0f);
}

FRAMEWORK_TEST(windows_virtual_keys_map_to_vellum_key_codes) {
    CHECK(key_code_from_virtual_key('A') == KeyCode::a);
    CHECK(key_code_from_virtual_key('9') == KeyCode::num9);
    CHECK(key_code_from_virtual_key(kVkLeft) == KeyCode::left);
    CHECK(key_code_from_virtual_key(kVkDelete) == KeyCode::delete_);
    CHECK(key_code_from_virtual_key(kVkF12) == KeyCode::f12);
    CHECK(key_code_from_virtual_key(kVkOem1) == KeyCode::semicolon);
    CHECK(key_code_from_virtual_key(kVkOemComma) == static_cast<KeyCode>(','));
    CHECK(key_code_from_virtual_key(kVkOem7) == KeyCode::apostrophe);
    CHECK(key_code_from_virtual_key(0xFF) == KeyCode::unknown);

    const auto mods = key_modifiers(true, true, true, true);
    CHECK((mods & kModShift) != 0);
    CHECK((mods & kModCtrl) != 0);
    CHECK((mods & kModAlt) != 0);
    CHECK((mods & kModMeta) != 0);
}

FRAMEWORK_TEST(windows_editor_surfaces_are_not_created_before_attach) {
    // Creating the Dawn surface in the host constructor configures it for the
    // hidden WS_POPUP HWND that exists before the DAW reparents the editor.
    SurfaceLifecycle lifecycle;
    CHECK(!(lifecycle.surfaces_created()));
}

FRAMEWORK_TEST(windows_editor_surfaces_are_created_once_on_attach) {
    SurfaceLifecycle lifecycle;
    CHECK(lifecycle.note_attached());
    CHECK(lifecycle.surfaces_created());
    // A redundant attach must not rebuild a live surface pair.
    CHECK(!(lifecycle.note_attached()));
    CHECK(lifecycle.surfaces_created());
}

FRAMEWORK_TEST(windows_editor_surfaces_are_rebuilt_across_a_detach_and_reattach) {
    // Closing and reopening the editor, or removing and re-adding the effect,
    // reparents the HWND. A surface configured for the previous parent must
    // not survive into the new one.
    SurfaceLifecycle lifecycle;
    CHECK(lifecycle.note_attached());
    CHECK(lifecycle.note_detached());
    CHECK(!(lifecycle.surfaces_created()));
    CHECK(lifecycle.note_attached());
    CHECK(lifecycle.surfaces_created());
}

FRAMEWORK_TEST(windows_editor_detach_without_surfaces_is_a_no_op) {
    SurfaceLifecycle lifecycle;
    CHECK(!(lifecycle.note_detached()));
    CHECK(!(lifecycle.surfaces_created()));
}

FRAMEWORK_TEST(windows_editor_retries_surface_creation_after_a_failure) {
    // Dawn adapter or Skia surface creation can fail. A half-built pair must
    // not read as initialized, or the next attach skips creation and the
    // editor stays black for the life of the plug-in instance.
    SurfaceLifecycle lifecycle;
    CHECK(lifecycle.note_attached());
    lifecycle.note_creation_failed();
    CHECK(!(lifecycle.surfaces_created()));
    CHECK(lifecycle.note_attached());
}
FRAMEWORK_TEST(windows_mouse_message_reports_every_button_held) {
    const auto bit = [](MouseButton button) { return HostPointerSession::button_bit(button); };
    CHECK(held_buttons(0) == 0);
    CHECK(held_buttons(kMkShift | kMkControl) == 0);
    CHECK(held_buttons(kMkLButton | kMkShift) == bit(MouseButton::left));
    CHECK(held_buttons(kMkRButton | kMkMButton) ==
          (bit(MouseButton::right) | bit(MouseButton::middle)));
}

FRAMEWORK_TEST(windows_alt_gr_is_not_a_shortcut) {
    CHECK(without_alt_gr(kModCtrl | kModAlt, true) == 0);
    CHECK(without_alt_gr(kModCtrl | kModAlt | kModShift, true) == kModShift);
    CHECK(without_alt_gr(kModCtrl | kModAlt, false) == (kModCtrl | kModAlt));
    CHECK(without_alt_gr(kModCtrl, true) == kModCtrl);
}

FRAMEWORK_TEST(windows_characters_join_surrogates_and_drop_control_codes) {
    CharacterInput input;
    CHECK(input.push(u'a') == u"a");
    CHECK(input.push(0x01).empty());
    CHECK(input.push(0x7F).empty());
    CHECK(input.push(0xD83D).empty());
    CHECK(input.push(0xDE00) == std::u16string({0xD83D, 0xDE00}));
    // Half a pair is dropped, and does not spoil what follows.
    CHECK(input.push(0xDE00).empty());
    CHECK(input.push(0xD83D).empty());
    CHECK(input.push(u'b') == u"b");
    CHECK(input.push(0xDE00).empty());
    CHECK(input.push(0xD83D).empty());
    input.reset();
    CHECK(input.push(0xDE00).empty());
}

FRAMEWORK_TEST(windows_character_messages_repeat_whole_characters) {
    CharacterInput input;
    CHECK(input.push(u'x', 3) == u"xxx");
    CHECK(input.push(u'x', 0) == u"x");
    // Only the low word is the count; the scan code stands above it.
    CHECK(input.push(u'x', 0x402D0002) == u"xx");
    CHECK(input.push(0xD83D, 2).empty());
    CHECK(input.push(0xDE00, 2) == std::u16string({0xD83D, 0xDE00, 0xD83D, 0xDE00}));
    CHECK(input.push(0x08, 3).empty());
}

FRAMEWORK_TEST(windows_cursor_follows_the_style) {
    using Style = View::CursorStyle;
    CHECK(system_cursor(Style::default_) == 32512);
    CHECK(system_cursor(Style::text) == 32513);
    CHECK(system_cursor(Style::horizontal_resize) == 32644);
    CHECK(system_cursor(Style::top_left_resize) == system_cursor(Style::bottom_right_resize));
    CHECK(system_cursor(Style::top_left_resize) != system_cursor(Style::top_right_resize));
    CHECK(system_cursor(Style::zoom_in) == 32512);
    // Only a hidden cursor is no cursor.
    CHECK(system_cursor(Style::invisible) == 0);
}

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
