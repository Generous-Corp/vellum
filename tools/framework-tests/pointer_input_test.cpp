// Portable pointer-input contracts the platform hosts rely on: the cursor a
// host publishes for a pointer position, and the attributes every wheel event
// carries through each wheel route.

#include "framework_test.hpp"

#include <vellum/view/hover_cursor.hpp>
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/view.hpp>

#include <cstdint>
#include <memory>

namespace {

using namespace vellum::view;

FRAMEWORK_TEST(a_disabled_painted_view_hides_the_cursor_of_the_view_beneath_it) {
    View root;
    root.set_bounds({0, 0, 200, 200});

    auto under_owned = std::make_unique<View>();
    under_owned->set_bounds({0, 0, 100, 100});
    under_owned->set_cursor(View::CursorStyle::pointer);
    auto* under = under_owned.get();
    root.add_child(std::move(under_owned));

    auto over_owned = std::make_unique<View>();
    over_owned->set_bounds({0, 0, 100, 100});
    over_owned->set_enabled(false);
    root.add_child(std::move(over_owned));

    // Control: the ordinary hover target is the view beneath, because a
    // disabled view is transparent to hit testing. Reading its cursor directly
    // answers `pointer`, so the checks below are meaningful only because these
    // hold.
    CHECK(hover_target_at(root, {50, 50}) == under);
    CHECK(hover_target_at(root, {50, 50})->cursor() == View::CursorStyle::pointer);

    const auto style = hover_cursor_under(root, {50, 50});
    CHECK(style.has_value());
    CHECK(style.value_or(View::CursorStyle::pointer) == View::CursorStyle::default_);
}

FRAMEWORK_TEST(hover_cursor_under_leaves_the_cursor_alone_when_nothing_is_painted) {
    View root;
    root.set_bounds({0, 0, 200, 200});
    CHECK(!hover_cursor_under(root, {500, 500}).has_value());

    auto child = std::make_unique<View>();
    child->set_bounds({0, 0, 100, 100});
    child->set_cursor(View::CursorStyle::text);
    root.add_child(std::move(child));
    CHECK(hover_cursor_under(root, {50, 50}) == View::CursorStyle::text);
}

class WheelScrollSpy : public View {
public:
    bool wants_wheel_scroll() const override { return true; }
    void on_mouse_event(const MouseEvent& e) override {
        ++hits;
        last = e;
    }
    int hits = 0;
    MouseEvent last{};
};

// A wheel-scroll pane with no hit-testable content: the empty-background
// fallback is the only route that reaches it.
class EmptyBackgroundWheelScrollSpy : public WheelScrollSpy {
public:
    View* hit_test(Point) override { return nullptr; }
};

class WheelPointerSpy : public View {
public:
    WheelPointerSpy() {
        on_pointer_event = [this](const MouseEvent& e) {
            if (e.is_wheel) {
                ++wheel_events;
                last = e;
            }
        };
    }
    int wheel_events = 0;
    MouseEvent last{};
};

WheelHost counting_host(int& counter) {
    WheelHost h;
    h.request_repaint = [&counter] { ++counter; };
    return h;
}

void check_wheel_routes_carry(bool precise) {
    WheelAttributes attributes;
    attributes.precise = precise;
    attributes.modifiers = kModShift;
    attributes.pixels_per_line = 100.0f;
    attributes.by_page = true;
    int repaints = 0;

    // A wants_wheel_scroll target under the cursor.
    {
        View root;
        root.set_bounds({0, 0, 400, 300});
        auto scroller = std::make_unique<WheelScrollSpy>();
        WheelScrollSpy* spy = scroller.get();
        spy->set_bounds({0, 0, 400, 300});
        root.add_child(std::move(scroller));
        deliver_mouse_wheel(root, {130, 70}, 0.0f, -1.0f, attributes, counting_host(repaints));
        CHECK(spy->hits == 1);
        CHECK(spy->last.is_wheel);
        CHECK(spy->last.scroll_precise == precise);
        CHECK(spy->last.scroll_pixels_per_line == 100.0f && spy->last.scroll_by_page);
        CHECK(spy->last.modifiers == kModShift);
        CHECK(spy->last.scroll_delta_y == -1.0f);
    }
    // The empty-background fallback into the pane under the cursor.
    {
        View root;
        root.set_bounds({0, 0, 200, 200});
        root.set_pointer_events(View::PointerEvents::box_none);
        auto scroller = std::make_unique<EmptyBackgroundWheelScrollSpy>();
        EmptyBackgroundWheelScrollSpy* spy = scroller.get();
        spy->set_bounds({0, 0, 200, 200});
        root.add_child(std::move(scroller));
        deliver_mouse_wheel(root, {10, 10}, 0.0f, -1.0f, attributes, counting_host(repaints));
        CHECK(spy->hits == 1);
        CHECK(spy->last.scroll_precise == precise);
        CHECK(spy->last.scroll_pixels_per_line == 100.0f && spy->last.scroll_by_page);
    }
    // The W3C bubble to a pointer-registered ancestor.
    {
        View root;
        root.set_bounds({0, 0, 400, 300});
        auto wrapper = std::make_unique<WheelPointerSpy>();
        WheelPointerSpy* wrap = wrapper.get();
        wrap->set_bounds({50, 40, 300, 200});
        auto leaf = std::make_unique<View>();
        leaf->set_bounds({10, 10, 100, 100});
        wrap->add_child(std::move(leaf));
        root.add_child(std::move(wrapper));
        deliver_mouse_wheel(root, {70, 60}, 0.0f, -1.0f, attributes, counting_host(repaints));
        CHECK(wrap->wheel_events == 1);
        CHECK(wrap->last.scroll_precise == precise);
        CHECK(wrap->last.scroll_pixels_per_line == 100.0f && wrap->last.scroll_by_page);
    }
}

FRAMEWORK_TEST(wheel_routes_carry_a_line_tick_as_not_precise) { check_wheel_routes_carry(false); }

FRAMEWORK_TEST(wheel_routes_carry_precise_scrolling_as_precise) { check_wheel_routes_carry(true); }

FRAMEWORK_TEST(wheel_delivery_without_attributes_keeps_treating_deltas_as_precise) {
    View root;
    root.set_bounds({0, 0, 400, 300});
    auto scroller = std::make_unique<WheelScrollSpy>();
    WheelScrollSpy* spy = scroller.get();
    spy->set_bounds({0, 0, 400, 300});
    root.add_child(std::move(scroller));
    int repaints = 0;
    deliver_mouse_wheel(root, {130, 70}, 0.0f, -1.0f, counting_host(repaints));
    deliver_mouse_wheel(root, {130, 70}, 0.0f, -1.0f, std::uint16_t{0}, counting_host(repaints));
    CHECK(spy->hits == 2);
    CHECK(spy->last.scroll_precise);
}

} // namespace

int main() { return framework_test::run_all(); }
