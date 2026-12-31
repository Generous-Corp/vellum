// The Android host's touch routing, driven without Android: which view each
// finger works, what a dropdown, an overlay or a gesture takes from it, and how
// a touch ends when the system cancels it or a callback destroys the host.

#include "framework_test.hpp"

#include "../../framework/core/view/platform/android/touch_router.hpp"

#include <vellum/view/gesture.hpp>

#include <functional>
#include <memory>
#include <optional>
#include <utility>
#include <vector>

namespace {

using namespace vellum::view;

class Cell : public View {
public:
    void on_mouse_event(const MouseEvent& event) override {
        View::on_mouse_event(event);
        ids.push_back(event.pointer_id);
        touch = touch && event.pointer_type == PointerType::touch;
    }
    void on_mouse_down(Point) override { ++presses; run(on_down); }
    void on_mouse_drag(Point point) override { ++drags; last = point; run(on_move); }
    void on_mouse_up(Point) override { ++releases; run(on_up); }
    void on_mouse_cancel(Point) override { ++cancels; run(on_cancel); }

    std::function<void()> on_down, on_move, on_up, on_cancel;
    std::vector<int> ids;
    Point last{};
    bool touch = true;
    int presses = 0, drags = 0, releases = 0, cancels = 0;

private:
    static void run(const std::function<void()>& hook) {
        if (const auto copy = hook) copy();
    }
};

// Takes the pointer at its first move.
class ClaimOnMove final : public GestureRecognizer {
protected:
    void on_pointer_event(const MouseEvent& event, const GestureContext&) override {
        if (event.phase == MousePhase::drag && state() == GestureState::possible)
            transition_to(GestureState::began);
    }
};

template <typename T = Cell> T* add(View& parent, Rect bounds) {
    auto owned = std::make_unique<T>();
    T* raw = owned.get();
    raw->set_bounds(bounds);
    parent.add_child(std::move(owned));
    return raw;
}

TouchPoint finger(int id, float x, float y) { return {.id = id, .position = {x, y}}; }

bool has_press_record(View& root) { return !root.tree_interaction().pressed_targets.empty(); }

struct Scene {
    Scene() {
        root.set_bounds({0, 0, 200, 100});
        a = add(root, {0, 0, 100, 100});
        b = add(root, {100, 0, 100, 100});
        a->on_click = [this] { ++clicks; };
    }
    View root;
    Cell* a;
    Cell* b;
    int clicks = 0;
    std::optional<TouchRouter> router{std::in_place, root};
};

FRAMEWORK_TEST(two_fingers_each_keep_the_view_they_pressed) {
    Scene s;
    CHECK(s.router->down(finger(0, 10, 10), 0));
    CHECK(s.router->down(finger(1, 110, 10), 0));
    // Both reports name both fingers; the first one has not moved.
    CHECK(s.router->move(finger(0, 10, 10), 0));
    CHECK(s.router->move(finger(1, 20, 30), 0));
    CHECK(s.a->drags == 0);
    CHECK(s.b->drags == 1);
    CHECK(s.b->last.x == -80 && s.b->last.y == 30);

    CHECK(s.router->up(finger(0, 10, 10), 0, false));
    CHECK(s.clicks == 1);
    CHECK(s.b->releases == 0);
    CHECK(s.router->up(finger(1, 20, 30), 0, false));
    CHECK(s.a->releases == 1);
    CHECK(s.b->releases == 1);
    CHECK((s.a->ids == std::vector<int>{0, 0}));
    CHECK((s.b->ids == std::vector<int>{1, 1, 1}));
    CHECK(s.a->touch && s.b->touch);
    CHECK(!has_press_record(s.root));
}

FRAMEWORK_TEST(a_cancelled_touch_clicks_nothing) {
    Scene s;
    CHECK(s.router->down(finger(0, 10, 10), 0));
    CHECK(s.router->down(finger(1, 110, 10), 0));
    CHECK(s.router->cancel_all());
    CHECK(s.a->cancels == 1 && s.b->cancels == 1);
    CHECK(s.a->releases == 0 && s.b->releases == 0);
    CHECK(s.clicks == 0);
    CHECK(!s.router->any_down());
    CHECK(!has_press_record(s.root));
    // The rest of the touch arrives late and reaches nothing.
    CHECK(s.router->move(finger(0, 20, 10), 0));
    CHECK(s.router->up(finger(0, 20, 10), 0, false));
    CHECK(s.a->drags == 0 && s.a->releases == 0);
}

FRAMEWORK_TEST(a_press_whose_release_was_lost_is_cancelled_by_the_next) {
    Scene s;
    CHECK(s.router->down(finger(0, 10, 10), 0));
    CHECK(s.router->down(finger(0, 110, 10), 0));
    CHECK(s.a->cancels == 1);
    CHECK(s.b->presses == 1);
}

FRAMEWORK_TEST(an_open_overlay_or_dropdown_takes_a_touch_before_the_view_under_it) {
    Scene s;
    auto* popup = add<View>(s.root, {150, 0, 50, 50});
    popup->set_overlay_consumes_outside_click(true);
    popup->claim_overlay();
    CHECK(s.router->down(finger(0, 10, 10), 0));
    CHECK(s.router->move(finger(0, 20, 10), 0));
    CHECK(s.router->up(finger(0, 20, 10), 0, false));
    CHECK(s.a->presses == 0 && s.a->drags == 0 && s.a->releases == 0);

    auto* combo = add<ComboBox>(s.root, {0, 0, 100, 20});
    combo->set_items({"one", "two", "three"});
    CHECK(s.router->down(finger(0, 50, 10), 0));
    CHECK(s.router->up(finger(0, 50, 10), 0, false));
    CHECK(enabled_open_popup_in(s.root) == combo);
    float x = 0, y = 0, w = 0, h = 0;
    CHECK(combo->dropdown_window_rect(x, y, w, h));
    const auto item = finger(0, x + w / 2, y + h / 2);
    CHECK(s.router->down(item, 0));
    CHECK(s.router->up(item, 0, false));
    CHECK(s.a->presses == 0);
    CHECK(!has_press_record(s.root));
}

FRAMEWORK_TEST(a_gesture_that_claims_a_touch_ends_the_press_without_a_click) {
    Scene s;
    s.a->add_gesture_recognizer(std::make_unique<ClaimOnMove>());
    CHECK(s.router->down(finger(0, 10, 10), 0));
    CHECK(s.a->presses == 1);
    CHECK(s.router->move(finger(0, 20, 10), 0));
    CHECK(s.a->releases == 1);
    CHECK(s.router->move(finger(0, 30, 10), 0));
    CHECK(s.router->up(finger(0, 30, 10), 0, false));
    CHECK(s.a->drags == 0);
    CHECK(s.a->releases == 1);
    CHECK(s.clicks == 0);
    CHECK(!has_press_record(s.root));
}

// The later sibling is in front in the plain tree, but the popover is drawn above it.
FRAMEWORK_TEST(a_recognizer_behind_an_open_popover_cannot_take_its_touch) {
    Scene s;
    auto* behind = add(s.root, {0, 0, 200, 100});
    auto& gesture = behind->add_gesture_recognizer(std::make_unique<ClaimOnMove>());
    s.a->claim_overlay();
    CHECK(s.router->down(finger(0, 10, 10), 0));
    CHECK(s.router->move(finger(0, 60, 10), 0));
    CHECK(gesture.state() == GestureState::possible);
    CHECK(s.router->up(finger(0, 60, 10), 0, false));
    CHECK(s.a->presses == 1 && s.a->drags == 1 && s.a->releases == 1);
    CHECK(behind->presses == 0 && behind->releases == 0);
    CHECK(!has_press_record(s.root));
}

FRAMEWORK_TEST(a_view_removed_under_a_finger_leaves_no_press) {
    Scene s;
    CHECK(s.router->down(finger(0, 10, 10), 0));
    s.a->on_move = [&] { s.root.remove_child(s.a); };
    CHECK(s.router->move(finger(0, 20, 10), 0));
    CHECK(s.router->move(finger(0, 30, 10), 0));
    CHECK(s.router->up(finger(0, 30, 10), 0, false));
    CHECK(s.clicks == 0);
    CHECK(!s.router->any_down());
    CHECK(!has_press_record(s.root));
}

FRAMEWORK_TEST(a_disabled_view_takes_no_touch) {
    Scene s;
    s.a->set_enabled(false);
    CHECK(s.router->down(finger(0, 10, 10), 0));
    CHECK(s.router->up(finger(0, 10, 10), 0, false));
    CHECK(s.a->presses == 0);
    CHECK(s.clicks == 0);
    CHECK(!has_press_record(s.root));
}

// A second finger is held each time, so its press must end with the host too.
FRAMEWORK_TEST(a_callback_may_destroy_the_host) {
    using Hook = std::function<void()> Cell::*;
    for (Hook hook : {&Cell::on_down, &Cell::on_move, &Cell::on_up, &Cell::on_cancel}) {
        Scene s;
        CHECK(s.router->down(finger(1, 110, 10), 0));
        s.a->*hook = [&] { s.router.reset(); };
        bool alive = s.router->down(finger(0, 10, 10), 0);
        if (alive) alive = s.router->move(finger(0, 20, 10), 0);
        if (alive) alive = s.router->up(finger(0, 20, 10), 0, hook == &Cell::on_cancel);
        CHECK(!alive);
        CHECK(!s.router);
        CHECK(!has_press_record(s.root));
    }
}

}  // namespace

int main() { return framework_test::run_all(); }
