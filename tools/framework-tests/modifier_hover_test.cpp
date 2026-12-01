// Two input contracts that need no pointer movement. A modifier key pressed
// or released on its own reaches the focused view and every view a pointer
// press is captured by, so a drag can switch to fine adjustment when Shift
// goes down after it began. And when a frame slides different content under
// a pointer that did not move, hover follows it with the enter, exit and
// positioned move a jiggle of the mouse would have produced.

#include "framework_test.hpp"

#include <vellum/view/hover_cursor.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <memory>
#include <vector>

namespace {

using namespace vellum::view;

class ModifierSpy : public View {
public:
    void on_modifier_keys_changed(Modifiers m) override { seen.push_back(m); }
    std::vector<Modifiers> seen;
};

struct Controls {
    View root;
    ModifierSpy* knob = nullptr;
    ModifierSpy* field = nullptr;
    ModifierSpy* bystander = nullptr;

    Controls() {
        root.set_bounds({0, 0, 400, 200});
        auto add = [&](float x) {
            auto v = std::make_unique<ModifierSpy>();
            auto* raw = v.get();
            raw->set_bounds({x, 10, 80, 80});
            raw->set_focusable(true);
            root.add_child(std::move(v));
            return raw;
        };
        knob = add(10);
        field = add(110);
        bystander = add(210);
    }
};

FRAMEWORK_TEST(a_modifier_change_reaches_the_view_a_drag_is_captured_by) {
    Controls c;
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0));
    deliver_mouse_drag(c.root, c.knob, {30, 40}, 0);

    CHECK(c.root.simulate_modifier_keys(kModShift));
    CHECK(c.knob->seen.size() == 1);
    CHECK(!c.knob->seen.empty() && c.knob->seen[0] == kModShift);

    // Release Shift: the full set held is now empty.
    CHECK(c.root.simulate_modifier_keys(0));
    CHECK(c.knob->seen.size() == 2);
    CHECK(c.knob->seen.size() == 2 && c.knob->seen[1] == 0);

    CHECK(c.field->seen.empty());
    CHECK(c.bystander->seen.empty());
}

FRAMEWORK_TEST(a_modifier_change_reaches_the_focused_view) {
    Controls c;
    CHECK(transfer_input_focus(c.root, c.field));
    CHECK(c.root.simulate_modifier_keys(kModShift | kModAlt));
    CHECK(c.field->seen.size() == 1);
    CHECK(!c.field->seen.empty() && c.field->seen[0] == (kModShift | kModAlt));
    CHECK(c.knob->seen.empty());
}

FRAMEWORK_TEST(a_view_both_focused_and_captured_is_told_once) {
    Controls c;
    CHECK(transfer_input_focus(c.root, c.knob));
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0));
    c.root.simulate_modifier_keys(kModShift);
    CHECK(c.knob->seen.size() == 1);
}

FRAMEWORK_TEST(after_the_release_no_view_is_captured) {
    Controls c;
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0));
    deliver_mouse_up(c.root, c.knob, {30, 30}, 0, 1, MouseUpHost{});
    CHECK(!c.root.simulate_modifier_keys(kModShift));
    CHECK(c.knob->seen.empty());
}

FRAMEWORK_TEST(a_cancelled_press_also_ends_the_capture) {
    Controls c;
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0));
    deliver_mouse_cancel(c.root, c.knob, {30, 30}, 0, 1, MouseButton::left, PointerAttributes{});
    CHECK(!c.root.simulate_modifier_keys(kModShift));
}

FRAMEWORK_TEST(a_disabled_view_is_not_told_about_modifier_changes) {
    Controls c;
    CHECK(transfer_input_focus(c.root, c.field));
    c.field->set_enabled(false);
    CHECK(!c.root.simulate_modifier_keys(kModShift));
    CHECK(c.field->seen.empty());
}

FRAMEWORK_TEST(each_touch_pointer_keeps_its_own_captured_view) {
    Controls c;
    PointerAttributes a, b;
    a.type = b.type = PointerType::touch;
    a.pointer_id = 1;
    b.pointer_id = 2;
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0, 1, true, MouseButton::left,
                             MouseDownHost{}, a));
    CHECK(deliver_mouse_down(c.root, c.bystander, {230, 30}, 0, 1, true, MouseButton::left,
                             MouseDownHost{}, b));

    c.root.simulate_modifier_keys(kModShift);
    CHECK(c.knob->seen.size() == 1);
    CHECK(c.bystander->seen.size() == 1);

    deliver_mouse_up(c.root, c.knob, {30, 30}, 0, 1, MouseUpHost{}, MouseButton::left, a);
    c.root.simulate_modifier_keys(0);
    CHECK(c.knob->seen.size() == 1);
    CHECK(c.bystander->seen.size() == 2);
}

FRAMEWORK_TEST(a_buttonless_move_ends_a_press_whose_release_was_lost) {
    Controls c;
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0));
    deliver_hover_move(c.root, {300, 150}); // the button is plainly up
    CHECK(!c.root.simulate_modifier_keys(kModShift));
    CHECK(c.knob->seen.empty());
}

FRAMEWORK_TEST(a_press_whose_target_left_the_tree_is_still_released) {
    Controls c;
    deliver_hover_move(c.root, {250, 50}); // over the bystander
    CHECK(c.bystander->is_hovered());
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0));
    auto removed = c.root.remove_child(c.knob);
    deliver_mouse_up(c.root, removed.get(), {30, 30}, 0, 1, MouseUpHost{});
    CHECK(!c.root.simulate_modifier_keys(kModShift));

    // A press record left behind would hold hover as if a button were still
    // down, so content moving under the still pointer would go unnoticed.
    c.bystander->set_bounds({210, 110, 80, 80});
    CHECK(reevaluate_stationary_hover(c.root));
    CHECK(!c.bystander->is_hovered());
}

class Row : public View {
public:
    void on_mouse_enter() override { ++enters; }
    void on_mouse_leave() override { ++leaves; }
    void on_hover_move(Point p) override {
        last_local = p;
        ++moves;
    }
    int enters = 0, leaves = 0, moves = 0;
    Point last_local{-1, -1};
};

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

FRAMEWORK_TEST(a_scrolled_list_moves_hover_to_the_row_now_under_a_still_pointer) {
    List list;
    deliver_hover_move(list.root, {50, 30}); // over row 1
    CHECK(list.rows[1]->is_hovered());
    CHECK(list.rows[1]->enters == 1);

    // Nothing has moved: the frame delivers nothing.
    CHECK(!reevaluate_stationary_hover(list.root));
    CHECK(list.rows[1]->moves == 1);

    list.scroll->set_scroll(0, 40); // row 3 is now under y = 30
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

    list.scroll->set_scroll(0, 5); // row 1 still under y = 30, 5 px further in
    CHECK(reevaluate_stationary_hover(list.root));
    CHECK(list.rows[1]->enters == 1);
    CHECK(list.rows[1]->leaves == 0);
    CHECK(list.rows[1]->moves == moves_before + 1);
    CHECK(list.rows[1]->last_local.y == 15.0f);
}

FRAMEWORK_TEST(damage_that_misses_the_pointer_does_no_work) {
    List list;
    deliver_hover_move(list.root, {50, 30});
    list.scroll->set_scroll(0, 40);

    CHECK(!reevaluate_stationary_hover(list.root, HoverDamage::region({0, 60, 200, 40})));
    CHECK(list.rows[1]->is_hovered()); // stale: the frame never touched it

    CHECK(reevaluate_stationary_hover(list.root, HoverDamage::region({0, 20, 200, 20})));
    CHECK(!list.rows[1]->is_hovered());
    CHECK(list.rows[3]->is_hovered());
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

FRAMEWORK_TEST(no_hover_is_synthesized_before_a_pointer_after_it_leaves_or_mid_press) {
    List list;
    CHECK(!reevaluate_stationary_hover(list.root));

    deliver_hover_move(list.root, {50, 30});
    list.root.simulate_hover({-1, -1}); // pointer exit
    list.scroll->set_scroll(0, 40);
    CHECK(!reevaluate_stationary_hover(list.root));
    CHECK(!list.rows[3]->is_hovered());

    deliver_hover_move(list.root, {50, 30});
    CHECK(deliver_mouse_down(list.root, list.rows[3], {50, 30}, 0));
    list.scroll->set_scroll(0, 80);
    CHECK(!reevaluate_stationary_hover(list.root));
    deliver_mouse_up(list.root, list.rows[3], {50, 30}, 0, 1, MouseUpHost{});
    CHECK(reevaluate_stationary_hover(list.root));
}

FRAMEWORK_TEST(the_per_frame_cursor_poll_also_repairs_hover) {
    List list;
    HoverCursorTracker tracker;
    deliver_hover_move(list.root, {50, 30});
    tracker.set_pointer({50, 30});
    tracker.poll(list.root);

    list.scroll->set_scroll(0, 40);
    tracker.poll(list.root);
    CHECK(list.rows[3]->is_hovered());
    CHECK(!list.rows[1]->is_hovered());
}

} // namespace

int main() { return framework_test::run_all(); }
