// A modifier key pressed or released on its own reaches the focused view and
// every view a pointer press is captured by, so a drag can switch to fine
// adjustment when Shift goes down after it began.

#include "framework_test.hpp"

#include <vellum/view/pointer_dispatch.hpp>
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
    CHECK(deliver_mouse_down(c.root, c.knob, {30, 30}, 0));
    auto removed = c.root.remove_child(c.knob);
    deliver_mouse_up(c.root, removed.get(), {30, 30}, 0, 1, MouseUpHost{});
    CHECK(!c.root.simulate_modifier_keys(kModShift));
}

} // namespace

int main() { return framework_test::run_all(); }
