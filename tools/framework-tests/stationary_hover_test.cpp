// When content moves under a pointer that did not move (a scroll, a layout
// change, a reparent), hover follows it with the exits, enters and positioned
// move a movement of the pointer would have produced, as the same device with
// the keys held now. It waits while a button of that pointer is down, works
// from the release point after a drag, keeps its state on each tree's own
// root, and survives hover callbacks that remove, destroy or replace views.

#include "framework_test.hpp"

#include <vellum/view/hover_cursor.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <cmath>
#include <cstddef>
#include <functional>
#include <string>
#include <cstring>
#include <memory>
#include <new>
#include <vector>

#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define STATIONARY_HOVER_TEST_ASAN 1
#endif
#endif
#if defined(__SANITIZE_ADDRESS__) && !defined(STATIONARY_HOVER_TEST_ASAN)
#define STATIONARY_HOVER_TEST_ASAN 1
#endif

namespace {

using namespace vellum::view;

class Row : public View {
public:
    void on_mouse_enter() override { ++enters; }
    void on_mouse_leave() override { ++leaves; }
    void on_hover_move(Point p) override {
        last_local = p;
        ++moves;
    }
    void on_mouse_event(const MouseEvent& event) override {
        if (event.phase == MousePhase::hover) hover_events.push_back(event);
    }
    int enters = 0, leaves = 0, moves = 0;
    Point last_local{-1, -1};
    std::vector<MouseEvent> hover_events;
};

// A view whose storage never goes back to the allocator. Deleting one fills
// it with a poison pattern and keeps the block, so a later use dereferences a
// poisoned pointer and faults at once rather than reading stale bytes that
// still look valid, and no replacement view can be placed at its address.
// Under AddressSanitizer the block is freed normally so the sanitizer reports
// the use instead.
class Doomed : public Row {
public:
    static void* operator new(std::size_t size) { return ::operator new(size); }
    static void operator delete(void* block, std::size_t size) noexcept {
        ++deletions();
#ifdef STATIONARY_HOVER_TEST_ASAN
        (void)size;
        ::operator delete(block);
#else
#if defined(_MSC_VER)
        // MSVC has no inline assembly on x64; a volatile fill is never dropped.
        auto* bytes = static_cast<volatile unsigned char*>(block);
        for (std::size_t index = 0; index < size; ++index) bytes[index] = 0xA5;
#else
        std::memset(block, 0xA5, size);
        // Keep the optimizer from dropping the fill as a store to dead storage.
        asm volatile("" : : "r"(block) : "memory");
#endif
#endif
    }
    static int& deletions() {
        static int count = 0;
        return count;
    }
};

template <typename T>
T* add(View& parent, Rect bounds) {
    auto owned = std::make_unique<T>();
    T* raw = owned.get();
    raw->set_bounds(bounds);
    parent.add_child(std::move(owned));
    return raw;
}

struct List {
    View root;
    ScrollView* scroll = nullptr;
    std::vector<Row*> rows;

    explicit List(int count = 10) {
        root.set_bounds({0, 0, 200, 100});
        auto sv = std::make_unique<ScrollView>();
        scroll = sv.get();
        scroll->set_bounds({0, 0, 200, 100});
        for (int i = 0; i < count; ++i) {
            auto row = std::make_unique<Row>();
            row->set_bounds({0, static_cast<float>(i * 20), 200, 20});
            rows.push_back(row.get());
            scroll->add_child(std::move(row));
        }
        scroll->set_content_size({200, static_cast<float>(count * 20)});
        root.add_child(std::move(sv));
    }
};

// Three cells side by side, 100 wide each.
struct Strip {
    View root;
    Row* a = nullptr;
    Row* b = nullptr;
    Row* c = nullptr;

    Strip() {
        root.set_bounds({0, 0, 300, 100});
        a = add<Row>(root, {0, 0, 100, 100});
        b = add<Row>(root, {100, 0, 100, 100});
        c = add<Row>(root, {200, 0, 100, 100});
    }
};

FRAMEWORK_TEST(a_scrolled_list_moves_hover_to_the_row_now_under_a_still_pointer) {
    List list;
    deliver_hover_move(list.root, {50, 30});  // over row 1
    CHECK(list.rows[1]->is_hovered());
    CHECK(list.rows[1]->enters == 1);

    // Nothing has moved: the frame delivers nothing.
    CHECK(!reevaluate_stationary_hover(list.root));
    CHECK(list.rows[1]->moves == 1);

    list.scroll->set_scroll(0, 40);  // row 3 is now under y = 30
    CHECK(reevaluate_stationary_hover(list.root));
    CHECK(!list.rows[1]->is_hovered());
    CHECK(list.rows[1]->leaves == 1);
    CHECK(list.rows[3]->is_hovered());
    CHECK(list.rows[3]->enters == 1);
    CHECK(list.rows[3]->last_local.y == 10.0f);

    CHECK(!reevaluate_stationary_hover(list.root));
    CHECK(list.rows[3]->enters == 1);
}

FRAMEWORK_TEST(the_same_row_moving_under_the_pointer_gets_a_positioned_move_only) {
    List list;
    deliver_hover_move(list.root, {50, 30});
    CHECK(list.rows[1]->is_hovered());
    const int moves_before = list.rows[1]->moves;

    list.scroll->set_scroll(0, 5);  // row 1 still under y = 30, 5 px further in
    CHECK(reevaluate_stationary_hover(list.root));
    CHECK(list.rows[1]->enters == 1);
    CHECK(list.rows[1]->leaves == 0);
    CHECK(list.rows[1]->moves == moves_before + 1);
    CHECK(list.rows[1]->last_local.y == 15.0f);
}

// A view whose key handler runs a hook, copied first so the hook may destroy
// the view, and the std::function member with it, while it runs.
class KeyTarget : public View {
public:
    bool on_key_event(const KeyEvent&) override {
        auto hook = on_key;
        if (hook) hook();
        return true;
    }
    std::function<void()> on_key;
};

KeyEvent escape_key() {
    KeyEvent key;
    key.key = KeyCode::escape;
    key.is_down = true;
    return key;
}

// Escape closes a popup: the key handler removes and destroys the very view it
// was delivered to. Delivery must not touch that view afterwards, and the
// tree's hover state must still settle.
FRAMEWORK_TEST(a_key_handler_that_destroys_its_focused_view_leaves_hover_settling) {
    Strip s;
    KeyTarget* popup = add<KeyTarget>(*s.c, {10, 10, 20, 20});
    deliver_hover_move(s.root, {50, 50});
    popup->on_key = [&s, popup] {
        auto owned = s.c->remove_child(popup);
        owned.reset();
    };
    CHECK(deliver_key_event(*popup, escape_key()));
    CHECK(s.c->child_count() == 0);

    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

// The handler only detaches its view; the tree it left must still settle.
FRAMEWORK_TEST(a_key_handler_that_detaches_its_focused_view_leaves_hover_settling) {
    Strip s;
    KeyTarget* popup = add<KeyTarget>(*s.c, {10, 10, 20, 20});
    deliver_hover_move(s.root, {50, 50});
    std::unique_ptr<View> detached;
    popup->on_key = [&s, &detached, popup] { detached = s.c->remove_child(popup); };
    CHECK(deliver_key_event(*popup, escape_key()));
    CHECK(detached != nullptr);

    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

// A frame painted from an exit callback of a hover pass that a host started
// directly settles at the pointer's new position, never back at the old one.
FRAMEWORK_TEST(a_frame_painted_by_an_exit_callback_settles_at_the_new_position) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Row* under = add<Row>(root, {0, 0, 100, 100});
    Row* over = add<Row>(root, {0, 0, 100, 100});
    Row* right = add<Row>(root, {100, 0, 100, 100});
    root.simulate_hover({50, 50});
    CHECK(over->is_hovered());
    CHECK(!under->is_hovered());

    over->on_hover_leave = [&] {
        over->set_visible(false);
        reevaluate_stationary_hover(root);  // the frame a repaint paints now
    };
    root.simulate_hover({150, 50});
    CHECK(right->is_hovered());
    CHECK(!under->is_hovered());
    CHECK(under->enters == 0);
    CHECK(!over->is_hovered());
}

FRAMEWORK_TEST(content_that_leaves_the_pointer_clears_hover) {
    List list(2);
    deliver_hover_move(list.root, {50, 30});
    CHECK(list.rows[1]->is_hovered());

    list.rows[1]->set_visible(false);
    CHECK(reevaluate_stationary_hover(list.root));
    CHECK(list.rows[1]->leaves == 1);
    CHECK(!list.rows[1]->is_hovered());
}

FRAMEWORK_TEST(no_hover_is_synthesized_before_a_pointer_or_after_it_leaves) {
    List list;
    CHECK(!reevaluate_stationary_hover(list.root));

    deliver_hover_move(list.root, {50, 30});
    list.root.simulate_hover({-1, -1});  // pointer exit
    list.scroll->set_scroll(0, 40);
    CHECK(!reevaluate_stationary_hover(list.root));
    CHECK(!list.rows[3]->is_hovered());
}

FRAMEWORK_TEST(no_hover_is_synthesized_while_any_button_of_the_pointer_is_down) {
    Strip s;
    deliver_hover_move(s.root, {50, 50});
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0, 1, true, MouseButton::left));
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0, 1, true, MouseButton::right));
    deliver_mouse_up(s.root, s.a, {50, 50}, 0, 1, MouseUpHost{}, MouseButton::left);

    // The right button of the chord is still down.
    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(s.root));
    CHECK(!s.b->is_hovered());

    deliver_mouse_up(s.root, s.a, {50, 50}, 0, 1, MouseUpHost{}, MouseButton::right);
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

FRAMEWORK_TEST(a_press_a_gesture_took_over_still_holds_hover_until_release) {
    Strip s;
    deliver_hover_move(s.root, {50, 50});
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0));
    // A recognizer took the press over; the button is still down.
    deliver_gesture_handoff(s.root, s.a, {50, 50}, 0, 1, MouseButton::left, PointerAttributes{});
    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(s.root));

    end_pointer_press(s.root, MouseButton::left, PointerAttributes{});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

FRAMEWORK_TEST(a_press_whose_target_left_the_tree_does_not_hold_hover) {
    Strip s;
    deliver_hover_move(s.root, {250, 50});  // over c
    CHECK(s.c->is_hovered());
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0));
    auto removed = s.root.remove_child(s.a);
    deliver_mouse_up(s.root, removed.get(), {250, 50}, 0, 1, MouseUpHost{});

    s.c->set_bounds({200, 100, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(!s.c->is_hovered());
}

// Resolving the cursor runs no callbacks; settling hover is the host's
// separate, explicit step.
FRAMEWORK_TEST(the_cursor_poll_runs_no_hover_callbacks) {
    List list;
    HoverCursorTracker tracker;
    deliver_hover_move(list.root, {50, 30});
    tracker.set_pointer({50, 30});
    tracker.poll(list.root);

    list.scroll->set_scroll(0, 40);
    tracker.poll(list.root);
    CHECK(list.rows[1]->is_hovered());
    CHECK(!list.rows[3]->is_hovered());
    CHECK(list.rows[3]->enters == 0);

    CHECK(reevaluate_stationary_hover(list.root));
    CHECK(list.rows[3]->is_hovered());
}

FRAMEWORK_TEST(a_press_on_a_disabled_view_holds_hover_until_release) {
    Strip s;
    deliver_hover_move(s.root, {50, 50});
    s.a->set_enabled(false);
    CHECK(!deliver_mouse_down(s.root, s.a, {50, 50}, 0));

    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(s.root));
    CHECK(!s.b->is_hovered());

    deliver_mouse_up(s.root, s.a, {50, 50}, 0, 1, MouseUpHost{});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

// A root whose hit test always answers the same leaf, so the leaf stays under
// the pointer however its ancestors' geometry changes.
class PinnedRoot : public View {
public:
    View* hit_test(Point) override { return pinned; }
    View* pinned = nullptr;
};

// A position that cannot be resolved changes once and then settles; it must
// not count as a change on every frame.
// A root whose own area is not a hit target, so a press there reaches nothing.
class OpenRoot : public View {
public:
    View* hit_test(Point p) override {
        View* hit = View::hit_test(p);
        return hit == this ? nullptr : hit;
    }
};

bool has_press_record(View& root) {
    return !root.tree_interaction().pressed_targets.empty();
}

// A press an open overlay consumes captures no view, but the button is held:
// a motion while it is held is no hover and keeps the press record, so no
// stationary hover runs until the release.
FRAMEWORK_TEST(a_motion_while_an_overlay_consumed_press_is_held_is_not_a_hover) {
    Strip s;
    View* popup = add<View>(s.root, {250, 0, 50, 50});
    deliver_hover_move(s.root, {50, 50});
    CHECK(s.a->is_hovered());
    popup->set_overlay_consumes_outside_click(true);
    popup->claim_overlay();

    // The host's press: recorded first, then spent on dismissing the popup.
    note_pointer_press(s.root, {50, 50}, 0, MouseButton::left, PointerAttributes{});
    CHECK(route_press_to_active_overlay(s.root, {50, 50}).consume_press);

    deliver_host_pointer_motion(s.root, {55, 50}, 0, nullptr, MouseButton::none, 1, true);
    CHECK(has_press_record(s.root));
    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(s.root));
    CHECK(!s.b->is_hovered());

    end_pointer_press(s.root, MouseButton::left, PointerAttributes{});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

FRAMEWORK_TEST(a_motion_while_a_press_on_nothing_is_held_is_not_a_hover) {
    OpenRoot root;
    root.set_bounds({0, 0, 200, 100});
    auto owned = std::make_unique<Row>();
    Row* cell = owned.get();
    cell->set_bounds({100, 0, 100, 100});
    root.add_child(std::move(owned));
    deliver_hover_move(root, {50, 50});

    note_pointer_press(root, {50, 50}, 0, MouseButton::left, PointerAttributes{});
    CHECK(root.hit_test({50, 50}) == nullptr);
    deliver_host_pointer_motion(root, {55, 50}, 0, nullptr, MouseButton::none, 1, true);
    CHECK(has_press_record(root));
    cell->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(root));
    CHECK(!cell->is_hovered());

    end_pointer_press(root, MouseButton::left, PointerAttributes{});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(cell->is_hovered());
}

// Focus went elsewhere mid-press, so the release may never arrive: the host
// cancels with its buttons lost, and stationary hover resumes without one.
FRAMEWORK_TEST(focus_lost_during_an_overlay_consumed_press_lets_hover_resume) {
    Strip s;
    View* popup = add<View>(s.root, {250, 0, 50, 50});
    deliver_hover_move(s.root, {50, 50});
    popup->set_overlay_consumes_outside_click(true);
    popup->claim_overlay();
    note_pointer_press(s.root, {50, 50}, 0, MouseButton::left, PointerAttributes{});
    CHECK(route_press_to_active_overlay(s.root, {50, 50}).consume_press);

    cancel_host_press(s.root, {50, 50}, 0, nullptr, MouseButton::none, 1, true);
    CHECK(!has_press_record(s.root));
    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());

    // The next motion, with no release ever seen, is an ordinary hover.
    deliver_host_pointer_motion(s.root, {60, 50}, 0, nullptr, MouseButton::none, 1, false);
    CHECK(s.b->is_hovered());
}

// A delivered press with capture, plus a second button held: losing focus
// cancels the captured view and ends both buttons' presses.
FRAMEWORK_TEST(focus_lost_during_a_captured_press_ends_every_held_button) {
    Strip s;
    deliver_hover_move(s.root, {50, 50});
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0, 1, true, MouseButton::left));
    note_pointer_press(s.root, {50, 50}, 0, MouseButton::right, PointerAttributes{});

    cancel_host_press(s.root, {50, 50}, 0, s.a, MouseButton::left, 1, true);
    CHECK(!has_press_record(s.root));
    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

// A refused press is cancelled for the view, but the button is still held:
// no stationary hover until its release.
FRAMEWORK_TEST(a_cancelled_press_whose_button_is_still_held_holds_hover) {
    Strip s;
    deliver_hover_move(s.root, {50, 50});
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0, 1, true, MouseButton::left));
    cancel_host_press(s.root, {50, 50}, 0, s.a, MouseButton::left, 1, false);
    CHECK(has_press_record(s.root));
    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(s.root));

    end_pointer_press(s.root, MouseButton::left, PointerAttributes{});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
}

// A frame loop that paints only when a repaint is owed must paint the hover a
// settle just established, even when nothing else asked for the frame.
FRAMEWORK_TEST(a_hover_change_owes_the_frame_a_repaint) {
    Strip s;
    deliver_hover_move(s.root, {50, 50});
    CHECK(!settle_stationary_hover_for_frame(s.root, false));  // nothing moved
    CHECK(settle_stationary_hover_for_frame(s.root, true));    // owed already

    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(settle_stationary_hover_for_frame(s.root, false));
    CHECK(s.b->is_hovered());
    CHECK(!settle_stationary_hover_for_frame(s.root, false));  // settled
}

FRAMEWORK_TEST(a_non_finite_hover_position_changes_once_then_settles) {
    PinnedRoot root;
    root.set_bounds({0, 0, 200, 100});
    View* middle = add<View>(root, {0, 0, 200, 100});
    Row* leaf = add<Row>(*middle, {0, 0, 100, 100});
    root.pinned = leaf;
    deliver_hover_move(root, {10, 10});
    CHECK(leaf->is_hovered());
    const int moves = leaf->moves;

    middle->set_bounds({std::nanf(""), 0, 200, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(leaf->moves == moves + 1);
    CHECK(!reevaluate_stationary_hover(root));
    CHECK(!reevaluate_stationary_hover(root));
    CHECK(leaf->moves == moves + 1);
}

FRAMEWORK_TEST(each_root_keeps_its_own_hover_pointer) {
    // Parentless, childless roots share the legacy process-wide interaction
    // fallback; hover must not.
    View first;
    View second;
    first.set_bounds({0, 0, 100, 100});
    second.set_bounds({0, 0, 100, 100});
    deliver_hover_move(first, {10, 10});
    CHECK(!reevaluate_stationary_hover(second));
}

// Hover follows the last physical position, which a drag and its release
// carry, not where the pointer was before the button went down.
FRAMEWORK_TEST(after_a_drag_hover_follows_the_release_point) {
    Strip s;
    deliver_hover_move(s.root, {50, 50});
    CHECK(s.a->is_hovered());
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0));
    deliver_mouse_drag(s.root, s.a, {150, 50}, 0, 1);
    deliver_mouse_up(s.root, s.a, {150, 50}, 0, 1, MouseUpHost{});

    // Layout swaps b and c; nothing moves the pointer. c is now under the
    // release point and a still sits under the pre-drag point.
    s.b->set_bounds({200, 0, 100, 100});
    s.c->set_bounds({100, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.c->is_hovered());
    CHECK(!s.a->is_hovered());
    CHECK(!s.b->is_hovered());
}

FRAMEWORK_TEST(a_synthesized_hover_keeps_the_device_and_the_newest_modifiers) {
    Strip s;
    PointerAttributes pen;
    pen.type = PointerType::pen;
    pen.pointer_id = 3;
    pen.pressure = 0.0f;
    pen.altitude_angle = 0.75f;
    pen.azimuth_angle = 1.25f;
    pen.movement_x = 4.0f;
    pen.movement_y = -2.0f;
    pen.has_movement_delta = true;
    deliver_hover_move(s.root, {50, 50}, kModShift, pen);
    CHECK(s.a->is_hovered());

    // Shift comes up and Alt goes down with the pointer still.
    deliver_modifier_keys_changed(s.root, kModAlt);

    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->is_hovered());
    CHECK(s.b->hover_events.size() == 1);
    if (s.b->hover_events.size() == 1) {
        const MouseEvent& e = s.b->hover_events[0];
        CHECK(e.phase == MousePhase::hover);
        CHECK(e.button == MouseButton::none);
        CHECK(!e.is_down);
        CHECK(e.pointer_type == PointerType::pen);
        CHECK(e.pointer_id == 3);
        CHECK(e.pressure == 0.0f);
        CHECK(e.altitude_angle == 0.75f);
        CHECK(e.azimuth_angle == 1.25f);
        CHECK(e.modifiers == kModAlt);
        CHECK(!e.has_movement_delta);
        CHECK(e.movement_x == 0.0f);
        CHECK(e.movement_y == 0.0f);
        CHECK(e.position.x == 50.0f && e.position.y == 50.0f);
    }
}

// A pen pressed, dragged and released at changing pressure: the hover
// synthesized afterwards carries the pressure of the release, the latest the
// pen reported, not the one of the hover before the press.
FRAMEWORK_TEST(a_synthesized_hover_after_a_pen_drag_carries_the_latest_pressure) {
    Strip s;
    PointerAttributes pen;
    pen.type = PointerType::pen;
    pen.pointer_id = 3;
    pen.pressure = 0.0f;
    deliver_hover_move(s.root, {50, 50}, 0, pen);
    pen.pressure = 0.6f;
    CHECK(deliver_mouse_down(s.root, s.a, {50, 50}, 0, 1, true, MouseButton::left,
                             MouseDownHost{}, pen));
    pen.pressure = 0.8f;
    deliver_mouse_drag(s.root, s.a, {60, 50}, 0, 1, MouseButton::left, pen);
    pen.pressure = 0.25f;
    deliver_mouse_up(s.root, s.a, {60, 50}, 0, 1, MouseUpHost{}, MouseButton::left, pen);

    s.a->set_bounds({100, 0, 100, 100});
    s.b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(s.root));
    CHECK(s.b->hover_events.size() == 1);
    if (s.b->hover_events.size() == 1) {
        CHECK(s.b->hover_events[0].pointer_type == PointerType::pen);
        CHECK(s.b->hover_events[0].pointer_id == 3);
        CHECK(s.b->hover_events[0].pressure == 0.25f);
    }
}

// The same leaf at the same screen and local position, now inside a different
// container: the old container's hover must end and the new one's begin.
FRAMEWORK_TEST(a_view_reparented_under_a_still_pointer_moves_hover_to_its_new_ancestors) {
    View root;
    root.set_bounds({0, 0, 300, 100});
    Row* first = add<Row>(root, {0, 0, 100, 100});
    Row* second = add<Row>(root, {200, 0, 100, 100});
    Row* leaf = add<Row>(*first, {10, 10, 50, 50});
    deliver_hover_move(root, {20, 20});
    CHECK(leaf->is_hovered());
    CHECK(first->is_hovered());
    CHECK(leaf->last_local.x == 10.0f && leaf->last_local.y == 10.0f);

    first->set_bounds({200, 0, 100, 100});
    second->set_bounds({0, 0, 100, 100});
    auto owned = first->remove_child(leaf);
    second->add_child(std::move(owned));

    CHECK(reevaluate_stationary_hover(root));
    CHECK(!first->is_hovered());
    CHECK(second->is_hovered());
    CHECK(leaf->is_hovered());
    CHECK(leaf->last_local.x == 10.0f && leaf->last_local.y == 10.0f);
    CHECK(!reevaluate_stationary_hover(root));
}

// An exit callback destroys the view the pass is about to enter.
FRAMEWORK_TEST(an_exit_callback_that_destroys_the_incoming_view_is_survived) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Row* a = add<Row>(root, {0, 0, 100, 100});
    Doomed* b = add<Doomed>(root, {100, 0, 100, 100});
    deliver_hover_move(root, {50, 50});
    CHECK(a->is_hovered());

    const int deleted_before = Doomed::deletions();
    a->on_hover_leave = [&root, b] {
        auto owned = root.remove_child(b);
        owned.reset();
    };
    // b slides under the still pointer; the frame notices.
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(Doomed::deletions() == deleted_before + 1);
    CHECK(!a->is_hovered());
    CHECK(root.child_count() == 1);
}

// An enter callback removes its own view; the view is retired, so the pass may
// still return through it, and nothing records or moves it afterwards.
FRAMEWORK_TEST(an_enter_callback_that_removes_its_own_view_is_survived) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Row* a = add<Row>(root, {0, 0, 100, 100});
    Doomed* b = add<Doomed>(root, {100, 0, 100, 100});
    deliver_hover_move(root, {50, 50});

    const int deleted_before = Doomed::deletions();
    b->on_hover_enter = [&root, b] { root.retire(root.remove_child(b)); };
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(Doomed::deletions() == deleted_before + 1);
    CHECK(root.child_count() == 1);
    CHECK(!a->is_hovered());
}

// An exit callback replaces the incoming view with a new one at the same place.
// The replacement was never under the pass's hit test, so it is not entered
// mid-pass; the next frame finds it and hovers it.
FRAMEWORK_TEST(a_view_replaced_by_an_exit_callback_is_hovered_on_the_next_frame) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Row* a = add<Row>(root, {0, 0, 100, 100});
    Doomed* b = add<Doomed>(root, {100, 0, 100, 100});
    deliver_hover_move(root, {50, 50});

    Row* replacement = nullptr;
    a->on_hover_leave = [&root, &replacement, b] {
        auto owned = root.remove_child(b);
        owned.reset();
        replacement = add<Row>(root, {0, 0, 100, 100});
    };
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(replacement != nullptr);
    if (!replacement) return;
    CHECK(replacement->enters == 0);
    a->on_hover_leave = nullptr;

    CHECK(reevaluate_stationary_hover(root));
    CHECK(replacement->is_hovered());
    CHECK(replacement->enters == 1);
    CHECK(!reevaluate_stationary_hover(root));
}

} // namespace

int main() { return framework_test::run_all(); }
