// A context menu leaves the tree whichever way it is closed, and tells its
// owner once: by Escape and by the host letting go of the overlay, as well as
// by a choice or a press beside its rows.

#include "framework_test.hpp"

#include <vellum/view/context_menu.hpp>
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/view.hpp>

#include <optional>
#include <vector>

using namespace vellum::view;

namespace {

struct Menu {
    View root;
    int closed = 0;
    std::optional<int> chosen;
    ContextMenu* menu = nullptr;

    Menu() {
        root.set_bounds({0, 0, 400, 300});
        open();
    }
    void open() {
        menu = ContextMenu::show(&root, {20, 20}, {{1, "One"}, {2, "Two"}}, [this](std::optional<int> id) {
            ++closed;
            chosen = id;
        });
    }
};

FRAMEWORK_TEST(escape_takes_the_menu_away) {
    Menu m;
    CHECK(m.root.child_count() == 1);
    CHECK(route_escape_to_active_overlay(m.root, 0, false) == OverlayEscapeResult::overlay);
    CHECK(m.root.child_count() == 0);
    CHECK(m.closed == 1);
    CHECK(!m.chosen.has_value());
    CHECK(route_escape_to_active_overlay(m.root, 0, false) == OverlayEscapeResult::none);
    CHECK(m.closed == 1);
}

FRAMEWORK_TEST(letting_go_of_the_overlay_takes_the_menu_away) {
    Menu m;
    m.menu->dismiss_claimed_overlay();
    CHECK(m.root.child_count() == 0);
    CHECK(m.closed == 1);
    CHECK(!m.chosen.has_value());
}

FRAMEWORK_TEST(a_choice_closes_once_and_is_passed_on) {
    Menu m;
    KeyEvent key;
    key.is_down = true;
    key.key = KeyCode::down;
    m.menu->on_key_event(key);
    key.key = KeyCode::enter;
    m.menu->on_key_event(key);
    CHECK(m.root.child_count() == 0);
    CHECK(m.closed == 1);
    CHECK(m.chosen == 1);
}

FRAMEWORK_TEST(a_menu_opened_over_another_closes_alone) {
    Menu m;
    int below = 0;
    ContextMenu::show(&m.root, {60, 60}, {{3, "Three"}}, [&](std::optional<int>) { ++below; });
    const auto open = m.root.child_count();
    CHECK(route_escape_to_active_overlay(m.root, 0, false) == OverlayEscapeResult::overlay);
    CHECK(m.root.child_count() == open - 1);
    CHECK(below == 1);
}

}  // namespace

int main() { return framework_test::run_all(); }
