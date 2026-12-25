// How far one wheel event scrolls each view that scrolls its own content. A
// line-based delta moves 40 pixels a line; a precise one moves its own pixels.

#include "framework_test.hpp"

#include <vellum/view/context_menu.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/tree_view.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/virtual_grid.hpp>
#include <vellum/view/virtual_list.hpp>

#include <cmath>
#include <functional>
#include <memory>
#include <string>
#include <vector>

using namespace vellum::view;

namespace {

MouseEvent wheel(float dx, float dy, bool precise, std::uint16_t modifiers = 0) {
    MouseEvent event;
    event.is_wheel = true;
    event.position = {10, 10};
    event.window_position = {10, 10};
    event.scroll_delta_x = dx;
    event.scroll_delta_y = dy;
    event.scroll_precise = precise;
    event.modifiers = modifiers;
    return event;
}

bool close_to(float a, float b) { return std::abs(a - b) < 0.01f; }

// `offset` is the view's vertical scroll offset, 0 at the start. Every view
// here can scroll by more than 1200 pixels; it is 200 or, for the menu, 400 high.
void check_scrolls(const char* name, View& view, const std::function<float()>& offset,
                   float page = 200.0f) {
    const auto moves = [&](float delta, bool precise, float pixels, std::uint16_t modifiers = 0) {
        const float before = offset();
        view.on_mouse_event(wheel(0, delta, precise, modifiers));
        const float moved = offset() - before;
        if (!close_to(moved, pixels)) std::printf("%s: %g moved %g, not %g\n", name, delta, moved, pixels);
        CHECK(close_to(moved, pixels));
    };
    CHECK(offset() == 0.0f);
    moves(1.0f, false, 40.0f);
    moves(-1.0f, false, -40.0f);
    // macOS accelerates a classic wheel: a slow notch is a tenth of a line and
    // a fast spin is many lines in one event.
    moves(0.1f, false, 4.0f);
    moves(30.0f, false, 1200.0f);
    moves(1.0f, false, 40.0f, kModShift);
    moves(1.0f, true, 1.0f);
    moves(-0.25f, true, -0.25f);
    moves(12.5f, true, 12.5f);
    moves(1.0f, true, 1.0f, kModShift);

    // A host may say how far the user wants a notch to scroll.
    const auto notch = [&](float delta, bool precise, float per_line, bool by_page) {
        MouseEvent event = wheel(0, delta, precise);
        event.scroll_pixels_per_line = per_line;
        event.scroll_by_page = by_page;
        const float before = offset();
        view.on_mouse_event(event);
        return offset() - before;
    };
    CHECK(close_to(notch(1.0f, false, 100.0f, false), 100.0f));
    CHECK(close_to(notch(-0.5f, false, 100.0f, false), -50.0f));
    CHECK(close_to(notch(1.0f, false, 0.0f, false), 0.0f));
    CHECK(close_to(notch(1.0f, true, 100.0f, true), 1.0f));
    CHECK(close_to(notch(1.0f, false, 0.0f, true), page * 0.875f));
}

std::vector<std::string> many_items() { return std::vector<std::string>(500, "item"); }

std::unique_ptr<View> wide_content() {
    auto content = std::make_unique<View>();
    content->set_bounds({0, 0, 9000, 9000});
    return content;
}

FRAMEWORK_TEST(scroll_view_scrolls_by_lines_or_pixels_on_both_axes) {
    ScrollView view;
    view.set_bounds({0, 0, 200, 200});
    view.set_direction(ScrollView::Direction::both);
    view.set_content_size({9000, 9000});
    check_scrolls("ScrollView", view, [&] { return view.scroll_y(); });
    view.on_mouse_event(wheel(2.0f, 0, false));
    CHECK(close_to(view.scroll_x(), 80.0f));
    view.on_mouse_event(wheel(2.0f, 0, true));
    CHECK(close_to(view.scroll_x(), 82.0f));
}

FRAMEWORK_TEST(overflow_scroll_scrolls_by_lines_or_pixels_on_both_axes) {
    // handle_scroll_wheel is what the shared wheel delivery calls.
    struct Pane : View {
        void on_mouse_event(const MouseEvent& event) override { handle_scroll_wheel(event); }
    } view;
    view.set_bounds({0, 0, 200, 200});
    view.set_overflow(View::Overflow::scroll);
    view.add_child(wide_content());
    check_scrolls("overflow: scroll", view, [&] { return view.scroll_offset_y(); });
    view.on_mouse_event(wheel(2.0f, 0, false));
    CHECK(close_to(view.scroll_offset_x(), 80.0f));
    view.on_mouse_event(wheel(2.0f, 0, true));
    CHECK(close_to(view.scroll_offset_x(), 82.0f));
}

FRAMEWORK_TEST(virtual_list_scrolls_by_lines_or_pixels) {
    VirtualList view;
    view.set_row_factory([](std::size_t) { return std::make_unique<View>(); });
    view.set_bounds({0, 0, 200, 200});
    view.set_row_height(20);
    view.set_row_count(500);
    check_scrolls("VirtualList", view, [&] { return view.scroll_y(); });
}

FRAMEWORK_TEST(virtual_grid_scrolls_by_lines_or_pixels) {
    VirtualGrid view;
    view.set_cell_factory([](std::size_t) { return std::make_unique<View>(); });
    view.set_bounds({0, 0, 200, 200});
    view.set_cell_size(50, 50);
    view.set_item_count(2000);
    check_scrolls("VirtualGrid", view, [&] { return view.scroll_y(); });
}

FRAMEWORK_TEST(multi_line_text_scrolls_by_lines_or_pixels) {
    TextEditor view;
    view.multi_line = true;
    view.set_bounds({0, 0, 200, 200});
    check_scrolls("TextEditor", view, [&] { return view.scroll_offset(); });
}

FRAMEWORK_TEST(tree_scrolls_by_lines_or_pixels) {
    TreeView view;
    view.set_bounds({0, 0, 200, 200});
    for (int i = 0; i < 500; ++i) view.root().add_child("node");
    check_scrolls("TreeView", view, [&] { return view.scroll_offset(); });
}

FRAMEWORK_TEST(long_context_menu_scrolls_by_lines_or_pixels) {
    ContextMenu view;
    view.set_bounds({0, 0, 400, 400});
    std::vector<ContextMenu::Item> items(500);
    for (std::size_t i = 0; i < items.size(); ++i) {
        items[i].id = static_cast<int>(i);
        items[i].label = "item";
    }
    view.set_items(std::move(items));
    check_scrolls("ContextMenu", view, [&] { return view.scroll_offset(); },
                  view.layout().box.height);
}

FRAMEWORK_TEST(list_box_scrolls_by_lines_or_pixels) {
    // The offset is private; a press at the top edge selects the row there.
    const auto row_after = [](float delta, bool precise) {
        ListBox view;
        view.set_bounds({0, 0, 200, 200});
        view.set_items(many_items());
        view.set_row_height(10);
        view.on_mouse_event(wheel(0, delta, precise));
        MouseEvent press;
        press.is_down = true;
        press.position = {10, 0.5f};
        view.on_mouse_event(press);
        return view.selected();
    };
    CHECK(row_after(1.0f, false) == 4);
    CHECK(row_after(0.5f, false) == 2);
    CHECK(row_after(30.0f, false) == 120);
    CHECK(row_after(1.0f, true) == 0);
    CHECK(row_after(30.0f, true) == 3);
}

FRAMEWORK_TEST(value_controls_still_read_the_raw_delta) {
    struct Knob : View {
        bool wants_wheel_value() const override { return true; }
        void on_wheel(float delta) override { last = delta; }
        float last = 0;
    };
    for (const bool precise : {false, true}) {
        View root;
        root.set_bounds({0, 0, 100, 100});
        auto child = std::make_unique<Knob>();
        Knob* knob = child.get();
        knob->set_bounds({0, 0, 100, 100});
        root.add_child(std::move(child));
        deliver_mouse_wheel(root, {10, 10}, 0.0f, 1.5f, WheelAttributes{0, precise}, WheelHost{});
        CHECK(knob->last == 1.5f);
    }
}

}  // namespace

int main() { return framework_test::run_all(); }
