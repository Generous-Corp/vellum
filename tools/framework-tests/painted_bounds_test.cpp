// View::painted_bounds_in_root(), the rect every accessibility provider reports:
// it must be where the view is painted and where a press reaches it, through
// scrolled lists, pinned rows and scaled containers.

#include "framework_test.hpp"

#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <cmath>
#include <memory>
#include <utility>

namespace {

using vellum::view::Point;
using vellum::view::Rect;
using vellum::view::ScrollView;
using vellum::view::View;

template <typename T = View>
T* add(View& parent, Rect bounds) {
    auto child = std::make_unique<T>();
    child->set_bounds(bounds);
    T* raw = child.get();
    parent.add_child(std::move(child));
    return raw;
}

bool is_at(const View& view, Rect expected) {
    const Rect at = view.painted_bounds_in_root();
    const auto near = [](float a, float b) { return std::abs(a - b) < 0.01f; };
    return near(at.x, expected.x) && near(at.y, expected.y) && near(at.width, expected.width) &&
           near(at.height, expected.height);
}

/// A press in the middle of the reported rect reaches the view itself.
bool press_reaches(View& root, const View& view) {
    const Rect at = view.painted_bounds_in_root();
    return root.hit_test({at.x + at.width * 0.5f, at.y + at.height * 0.5f}) == &view;
}

FRAMEWORK_TEST(an_unmoved_view_is_at_the_sum_of_its_parents_origins) {
    View root;
    root.set_bounds({0, 0, 400, 400});
    View* panel = add(root, {20, 30, 200, 200});
    View* button = add(*panel, {5, 7, 40, 20});
    CHECK(is_at(*button, {25, 37, 40, 20}));
    CHECK(press_reaches(root, *button));
}

FRAMEWORK_TEST(a_scrolled_row_is_where_it_is_drawn) {
    View root;
    root.set_bounds({0, 0, 400, 400});
    auto* list = add<ScrollView>(root, {10, 50, 200, 100});
    list->set_direction(ScrollView::Direction::both);
    list->set_content_size({300, 400});
    View* row = add(*list, {0, 120, 180, 40});
    View* button = add(*row, {30, 10, 40, 20});
    CHECK(is_at(*button, {40, 180, 40, 20}));

    list->set_scroll(15, 90);
    CHECK(is_at(*row, {-5, 80, 180, 40}));
    CHECK(is_at(*button, {25, 90, 40, 20}));
    CHECK(press_reaches(root, *button));

    list->set_scroll(0, 0);
    CHECK(is_at(*button, {40, 180, 40, 20}));
}

FRAMEWORK_TEST(a_pinned_row_stays_while_the_list_scrolls) {
    View root;
    root.set_bounds({0, 0, 400, 400});
    auto* list = add<ScrollView>(root, {0, 40, 200, 100});
    list->set_content_size({200, 400});
    View* header = add(*list, {0, 0, 200, 20});
    header->set_position(View::Position::sticky);
    list->set_scroll(0, 60);
    CHECK(is_at(*header, {0, 40, 200, 20}));
}

FRAMEWORK_TEST(a_scaled_view_and_its_children_report_their_drawn_size) {
    View root;
    root.set_bounds({0, 0, 400, 400});
    View* panel = add(root, {100, 100, 100, 100});
    panel->set_transform_origin(0, 0);
    panel->set_scale(2);
    View* button = add(*panel, {10, 20, 30, 15});
    CHECK(is_at(*panel, {100, 100, 200, 200}));
    CHECK(is_at(*button, {120, 140, 60, 30}));
    CHECK(press_reaches(root, *button));
}

FRAMEWORK_TEST(a_scrolled_list_inside_a_scaled_view_combines_both) {
    View root;
    root.set_bounds({0, 0, 400, 400});
    View* panel = add(root, {40, 20, 150, 150});
    panel->set_transform_origin(0, 0);
    panel->set_scale(1.5f);
    auto* list = add<ScrollView>(*panel, {10, 10, 100, 100});
    list->set_content_size({100, 300});
    View* row = add(*list, {0, 100, 80, 20});
    list->set_scroll(0, 60);
    // In the panel the row is at (10, 10 + 100 - 60); the panel draws it 1.5 times as large.
    CHECK(is_at(*row, {55, 95, 120, 30}));
    CHECK(press_reaches(root, *row));
}

FRAMEWORK_TEST(the_repaint_rect_keeps_its_margin) {
    View view;
    view.set_bounds({0, 0, 100, 100});
    view.set_transform_origin(0, 0);
    view.set_scale(2);
    const Rect dirty = view.map_rect_through_own_transform({10, 10, 20, 20});
    CHECK(dirty.x == 19 && dirty.y == 19 && dirty.width == 42 && dirty.height == 42);
}

}  // namespace

int main() { return framework_test::run_all(); }
