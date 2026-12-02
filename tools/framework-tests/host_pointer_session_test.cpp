// The press, motion and release routing the SDL window host runs, driven
// without a window. A button held down blocks the stationary-hover settle
// however its press was routed: one an open overlay consumes, and one that
// lands on no view, hold it exactly as a delivered press does, until the
// release. A release the platform never delivered is caught from a motion's
// own button state.

#include "framework_test.hpp"

#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/view.hpp>

#include <cstdint>
#include <memory>

namespace {

using namespace vellum::view;

class Cell : public View {
public:
    void on_mouse_enter() override { ++enters; }
    void on_mouse_down(Point) override { ++presses; }
    void on_mouse_up(Point) override { ++releases; }
    void on_mouse_cancel(Point) override { ++cancels; }
    int enters = 0;
    int presses = 0;
    int releases = 0;
    int cancels = 0;
};

bool has_press_record(View& root) {
    return !root.tree_interaction().pressed_targets.empty();
}

// A root whose own area is not a hit target, so a press there reaches nothing.
class OpenRoot : public View {
public:
    View* hit_test(Point p) override {
        View* hit = View::hit_test(p);
        return hit == this ? nullptr : hit;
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

FRAMEWORK_TEST(a_press_an_overlay_consumes_holds_hover_until_release) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    View* popup = add<View>(root, {150, 0, 50, 50});
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(a->is_hovered());
    popup->set_overlay_consumes_outside_click(true);
    popup->claim_overlay();

    // The press lands outside the popup and is spent on dismissing it.
    CHECK(!session.press({50, 50}, MouseButton::left, 0, 1));
    CHECK(a->presses == 0);
    b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(root));
    CHECK(!b->is_hovered());

    session.release({50, 50}, MouseButton::left, 0);
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

FRAMEWORK_TEST(a_press_that_hits_nothing_holds_hover_until_release) {
    OpenRoot root;
    root.set_bounds({0, 0, 200, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(!session.press({50, 50}, MouseButton::left, 0, 1));
    b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(root));
    CHECK(!b->is_hovered());

    session.release({50, 50}, MouseButton::left, 0);
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// A press delivered to a view, the ordinary path, still holds and ends.
FRAMEWORK_TEST(a_delivered_press_holds_hover_until_release) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(session.press({50, 50}, MouseButton::left, 0, 1));
    CHECK(a->presses == 1);
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(!reevaluate_stationary_hover(root));

    session.release({50, 50}, MouseButton::left, 0);
    CHECK(session.button() == MouseButton::none);
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// A press on nothing whose release never arrives: the next motion reports
// the button up, so the press ends and stationary hover resumes.
FRAMEWORK_TEST(a_motion_showing_an_unseen_release_ends_an_uncaptured_press) {
    OpenRoot root;
    root.set_bounds({0, 0, 200, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    HostPointerSession session(root);
    const std::uint8_t left = HostPointerSession::button_bit(MouseButton::left);

    deliver_hover_move(root, {50, 50});
    CHECK(!session.press({50, 50}, MouseButton::left, 0, 1));
    session.motion({55, 50}, 0, left);  // still held: no hover, record kept
    CHECK(session.any_held());
    CHECK(has_press_record(root));

    CHECK(!session.motion({55, 50}, 0, 0));  // the button is up: no capture to end
    CHECK(!session.any_held());
    CHECK(!has_press_record(root));
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

// The captured press's release never arrives: the view hears a cancel, never
// a release, so no click fires, and hover resumes.
FRAMEWORK_TEST(a_motion_showing_an_unseen_release_cancels_the_captured_press) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = add<Cell>(root, {0, 0, 100, 100});
    Cell* b = add<Cell>(root, {100, 0, 100, 100});
    int clicks = 0;
    a->on_click = [&clicks] { ++clicks; };
    HostPointerSession session(root);

    deliver_hover_move(root, {50, 50});
    CHECK(session.press({50, 50}, MouseButton::left, 0, 1));
    CHECK(session.button() == MouseButton::left);

    CHECK(session.motion({50, 50}, 0, 0));  // ended the capture
    CHECK(session.button() == MouseButton::none);
    CHECK(a->cancels == 1);
    CHECK(a->releases == 0);
    CHECK(clicks == 0);
    CHECK(!has_press_record(root));
    a->set_bounds({100, 0, 100, 100});
    b->set_bounds({0, 0, 100, 100});
    CHECK(reevaluate_stationary_hover(root));
    CHECK(b->is_hovered());
}

} // namespace

int main() { return framework_test::run_all(); }
