// Browser input against a live View tree. The DOM side is input_web.cpp's.

#include "../src/input_router.hpp"

#include <vellum/view/gesture.hpp>
#include <vellum/view/text_editor.hpp>

#include <cstdio>
#include <functional>
#include <memory>
#include <string>

using namespace vellum::view;
using namespace vellum::view::web;

namespace {

int failures = 0;

void check(bool ok, const char* what) {
    if (!ok) {
        std::printf("FAIL %s\n", what);
        ++failures;
    }
}

// Records what it receives, in its own coordinates.
class Spy : public View {
public:
    Spy() { set_focusable(true); }
    void on_mouse_down(Point at) override {
        ++downs;
        last = at;
    }
    void on_mouse_drag(Point at) override {
        ++drags;
        last = at;
        if (on_dragged)
            on_dragged();
    }
    void on_mouse_up(Point) override { ++ups; }
    void on_mouse_cancel(Point) override { ++cancels; }
    void on_mouse_event(const MouseEvent& event) override {
        event_seen = event;
        if (on_event)
            on_event(event);
    }
    void on_modifier_keys_changed(Modifiers held) override { modifiers = held; }

    int downs = 0, drags = 0, ups = 0, cancels = 0;
    Point last{};
    MouseEvent event_seen{};
    Modifiers modifiers = 0;
    std::function<void()> on_dragged;
    std::function<void(const MouseEvent&)> on_event;
};

template <typename T>
T* add(View& parent, Rect bounds) {
    auto owned = std::make_unique<T>();
    T* view = owned.get();
    view->set_bounds(bounds);
    parent.add_child(std::move(owned));
    return view;
}

PointerInput mouse(Point at, MouseButton button, std::uint8_t held, double time_ms = 0) {
    PointerInput input;
    input.position = at;
    input.button = button;
    input.held = held;
    input.time_ms = time_ms;
    return input;
}

PointerInput touch(int id, Point at, MouseButton button = MouseButton::left) {
    PointerInput input;
    input.position = at;
    input.button = button;
    input.held = 1;
    input.pointer.pointer_id = id;
    input.pointer.type = PointerType::touch;
    return input;
}

PointerInput pen(Point at, MouseButton button) {
    PointerInput input = touch(0, at, button);
    input.pointer.type = PointerType::pen;
    return input;
}

struct Page {
    View root;
    int repaints = 0;
    std::unique_ptr<WebInputRouter> router;
    Page() {
        root.set_bounds({0, 0, 400, 200});
        router = std::make_unique<WebInputRouter>(root, [this] { ++repaints; });
    }
};

void test_translation() {
    check(key_code("A") == KeyCode::a && key_code("7") == KeyCode::num7 &&
              key_code(" ") == KeyCode::space, "characters map to keys");
    check(key_code("ArrowLeft") == KeyCode::left && key_code("Backspace") == KeyCode::backspace &&
              key_code("F12") == KeyCode::f12 && key_code("End") == KeyCode::end_,
          "named keys map to keys");
    check(key_code("F13") == KeyCode::unknown && key_code("Shift") == KeyCode::unknown &&
              key_code("") == KeyCode::unknown && key_code("\u00e9") == KeyCode::unknown,
          "other keys are unknown");
    check(modifier_flags(true, false, true, false, false) == (kModShift | kModAlt),
          "modifiers map to flags");
    check(is_main_modifier(modifier_flags(false, false, false, true, true)),
          "Command is the main modifier on an Apple device");
    check(!is_main_modifier(modifier_flags(false, false, false, true, false)),
          "the Windows key is not");
    check(wheel_pixels(3, 0, 600) == 3 && wheel_pixels(3, 1, 600) == 48 &&
              wheel_pixels(1, 2, 600) == 600, "wheel deltas become pixels");
}

void test_mouse() {
    Page page;
    Spy* knob = add<Spy>(page.root, {100, 50, 100, 100});
    Spy* other = add<Spy>(page.root, {250, 50, 100, 100});
    int clicks = 0;
    knob->on_click = [&] { ++clicks; };

    page.router->pointer_down(mouse({130, 70}, MouseButton::left, 1));
    check(knob->downs == 1 && knob->last.x == 30 && knob->last.y == 20,
          "a press reaches the view in its own coordinates");
    check(focused_input_under_root(page.root) == knob && page.repaints == 1,
          "a press focuses and repaints");
    page.router->pointer_move(mouse({300, 90}, MouseButton::none, 1));
    check(knob->drags == 1 && knob->last.x == 200 && other->downs == 0,
          "a drag stays with the pressed view");
    page.router->pointer_up(mouse({130, 70}, MouseButton::left, 0));
    check(knob->ups == 1 && clicks == 1, "a release over the view clicks it");

    page.router->pointer_move(mouse({300, 90}, MouseButton::none, 0));
    check(other->is_hovered() && !knob->is_hovered(), "a move with nothing pressed hovers");
    page.router->pointer_leave();
    check(!other->is_hovered(), "leaving the canvas ends the hover");

    page.router->pointer_down(mouse({130, 70}, MouseButton::left, 1, 5000));
    page.router->pointer_move(mouse({130, 80}, MouseButton::none, 0, 5010));
    check(knob->cancels == 1 && clicks == 1, "a release the page never saw cancels the press");
}

void test_clicks() {
    Page page;
    Spy* view = add<Spy>(page.root, {0, 0, 400, 200});
    const auto press = [&](Point at, double time_ms, MouseButton button = MouseButton::left) {
        page.router->pointer_down(
            mouse(at, button, HostPointerSession::button_bit(button), time_ms));
        const int count = view->event_seen.click_count;
        page.router->pointer_up(mouse(at, button, 0, time_ms + 20));
        return count;
    };
    check(press({50, 50}, 1000) == 1 && press({52, 50}, 1200) == 2 && press({52, 50}, 1400) == 3,
          "quick presses in one place count up");
    check(press({52, 50}, 2400) == 1, "a slow press starts again");
    check(press({90, 50}, 2500) == 1, "so does a press elsewhere");
    check(press({90, 50}, 2600, MouseButton::right) == 1, "and one with another button");
}

void test_second_button() {
    Page page;
    Spy* view = add<Spy>(page.root, {0, 0, 400, 200});
    page.router->pointer_down(mouse({50, 50}, MouseButton::left, 1));
    page.router->pointer_move(mouse({50, 50}, MouseButton::right, 3));
    page.router->pointer_move(mouse({50, 50}, MouseButton::left, 2));
    check(view->downs == 1 && view->ups == 1,
          "the first button is released while the second is down");
    const int drags = view->drags;
    page.router->pointer_move(mouse({60, 50}, MouseButton::none, 2));
    check(view->drags == drags, "and the second drags nothing");
    page.router->pointer_up(mouse({60, 50}, MouseButton::right, 0));
    check(view->ups == 1, "nor is its release delivered");
}

void test_touch() {
    Page page;
    Spy* left = add<Spy>(page.root, {0, 0, 190, 200});
    Spy* right = add<Spy>(page.root, {210, 0, 190, 200});
    int clicks = 0;
    left->on_click = [&] { ++clicks; };
    page.router->pointer_down(touch(0, {50, 50}));
    page.router->pointer_down(touch(22, {250, 50}));
    check(left->event_seen.isTouch() && right->event_seen.pointer_id == 22,
          "each finger presses its own view, as a touch");
    page.router->pointer_move(touch(22, {250, 60}, MouseButton::none));
    page.router->pointer_move(touch(0, {50, 80}, MouseButton::none));
    check(left->drags == 1 && right->drags == 1 && right->last.y == 60 && left->last.y == 80,
          "and drags it");
    page.router->pointer_up(touch(0, {50, 80}));
    page.router->pointer_move(touch(22, {250, 70}, MouseButton::none));
    check(left->ups == 1 && clicks == 1 && right->drags == 2 && right->ups == 0,
          "one finger lifting leaves the other pressed");
    page.router->pointer_cancel(touch(22, {250, 70}));
    check(right->cancels == 1 && right->ups == 0, "a cancelled touch cancels its press");
    page.router->pointer_move(touch(22, {50, 70}, MouseButton::none));
    check(!left->is_hovered() && !right->is_hovered(), "a finger never hovers");

    PointerInput stylus = pen({50, 50}, MouseButton::none);
    stylus.pointer.pressure = 0.75f;
    page.router->pointer_move(stylus);
    check(left->is_hovered(), "a pen does");
    stylus.button = MouseButton::left;
    page.router->pointer_down(stylus);
    check(left->event_seen.isPen() && left->event_seen.pressure == 0.75f,
          "and carries its pressure");
    page.router->pointer_up(stylus);
}

// The browser calls both of these primary, which the page passes on as id 0.
void test_pen_with_touch() {
    Page page;
    Spy* knob = add<Spy>(page.root, {0, 0, 100, 100});
    Spy* sheet = add<Spy>(page.root, {200, 0, 100, 100});
    page.router->pointer_down(touch(0, {10, 10}));
    page.router->pointer_down(pen({210, 10}, MouseButton::left));
    check(knob->cancels == 0 && sheet->downs == 1, "a pen does not end a touch");
    check(knob->event_seen.isPrimary() &&
              sheet->event_seen.pointer_id != knob->event_seen.pointer_id,
          "and has an id of its own");
    page.router->pointer_move(touch(0, {20, 10}, MouseButton::none));
    page.router->pointer_move(pen({230, 10}, MouseButton::none));
    check(knob->drags == 1 && knob->last.x == 20 && sheet->drags == 1 && sheet->last.x == 30,
          "each drags its own view");
    page.router->pointer_up(touch(0, {20, 10}));
    page.router->pointer_move(pen({240, 10}, MouseButton::none));
    check(knob->ups == 1 && sheet->drags == 2, "the pen goes on when the touch ends");
    page.router->pointer_cancel(pen({240, 10}, MouseButton::none));
    check(sheet->cancels == 1 && knob->cancels == 0, "and ends by itself");
}

void test_gesture() {
    for (const bool by_touch : {false, true}) {
        Page page;
        Spy* view = add<Spy>(page.root, {0, 0, 400, 200});
        int panned = 0;
        auto pan = std::make_unique<PanRecognizer>();
        pan->on_changed = [&](GestureRecognizer&) { ++panned; };
        view->add_gesture_recognizer(std::move(pan));
        page.router->pointer_down(by_touch ? touch(0, {50, 50})
                                           : mouse({50, 50}, MouseButton::left, 1));
        check(view->downs == 1, "a recognizer that has not claimed the press leaves it alone");
        for (float x = 70; x <= 150; x += 20)
            page.router->pointer_move(by_touch ? touch(0, {x, 50}, MouseButton::none)
                                               : mouse({x, 50}, MouseButton::none, 1));
        page.router->pointer_up(by_touch ? touch(0, {150, 50})
                                         : mouse({150, 50}, MouseButton::left, 0));
        check(panned > 0 && view->drags == 0 && view->ups == 1,
              "one that claims it takes the drag, and the view's press is closed once");
    }
}

void test_pen_buttons() {
    Page page;
    Spy* views[2];
    int panned[2] = {};
    for (int i = 0; i < 2; ++i) {
        views[i] = add<Spy>(page.root, {200.0f * i, 0, 200, 200});
        auto pan = std::make_unique<PanRecognizer>();
        pan->on_changed = [&panned, i](GestureRecognizer&) { ++panned[i]; };
        views[i]->add_gesture_recognizer(std::move(pan));
    }
    const auto drag = [&](auto device, float x, MouseButton button) {
        page.router->pointer_down(device(Point{x, 50}, button));
        for (int step = 1; step <= 5; ++step)
            page.router->pointer_move(device(Point{x + 20 * step, 50}, MouseButton::none));
    };
    const auto finger = [](Point at, MouseButton button) { return touch(0, at, button); };
    drag(pen, 10, MouseButton::right);
    page.router->pointer_up(pen({110, 50}, MouseButton::right));
    check(panned[0] == 0 && views[0]->event_seen.button == MouseButton::right,
          "a pen's barrel button presses the view and no recognizer");
    drag(finger, 210, MouseButton::left);
    page.router->pointer_up(finger({310, 50}, MouseButton::left));
    check(panned[0] == 0 && panned[1] > 0, "and leaves the next gesture to its own view");

    drag(finger, 210, MouseButton::left);
    const int before = panned[1];
    page.router->pointer_down(pen({10, 50}, MouseButton::right));
    page.router->pointer_cancel(pen({10, 50}, MouseButton::none));
    page.router->pointer_move(finger({330, 50}, MouseButton::none));
    check(panned[1] > before, "a cancelled one does not end a finger's gesture");
    page.router->pointer_up(finger({330, 50}, MouseButton::left));

    int menus = 0;
    Point where{};
    views[1]->on_context_menu = [&](Point at) {
        ++menus;
        where = at;
    };
    views[1]->event_seen = {};
    page.router->pointer_down(pen({230, 40}, MouseButton::right));
    page.router->pointer_up(pen({230, 40}, MouseButton::right));
    check(menus == 1 && where.x == 30 && where.y == 40 &&
              views[1]->event_seen.button != MouseButton::right,
          "the barrel button opens a context menu in place of a press");

    const int downs = views[0]->downs;
    views[0]->event_seen = {};
    drag(pen, 10, MouseButton::none);
    page.router->pointer_up(pen({110, 50}, MouseButton::none));
    check(views[0]->downs == downs && !views[0]->event_seen.is_down, "a pen's eraser presses nothing");
}

void test_teardown() {
    {
        Page page;
        Spy* view = add<Spy>(page.root, {0, 0, 400, 200});
        std::unique_ptr<View> removed;
        view->on_dragged = [&] { removed = page.root.remove_child(view); };
        page.router->pointer_down(touch(0, {50, 50}));
        page.router->pointer_move(touch(0, {60, 50}, MouseButton::none));
        removed.reset();
        page.router->pointer_move(touch(0, {70, 50}, MouseButton::none));
        page.router->pointer_up(touch(0, {70, 50}));
        check(focused_input_under_root(page.root) == nullptr,
              "a view may be removed and destroyed mid-drag");
        check(page.router->key("a", true, false, 0) == PluginKeyDisposition::forward_to_host,
              "and a key then reaches nothing");
    }
    for (const bool by_touch : {false, true})
        for (const auto phase : {MousePhase::press, MousePhase::drag, MousePhase::release}) {
            Page page;
            Spy* view = add<Spy>(page.root, {0, 0, 400, 200});
            view->on_event = [&](const MouseEvent& event) {
                if (event.phase == phase)
                    page.router.reset();
            };
            page.router->pointer_down(by_touch ? touch(0, {5, 5})
                                               : mouse({5, 5}, MouseButton::left, 1));
            if (page.router)
                page.router->pointer_move(by_touch ? touch(0, {9, 5}, MouseButton::none)
                                                   : mouse({9, 5}, MouseButton::none, 1));
            if (page.router)
                page.router->pointer_up(by_touch ? touch(0, {9, 5})
                                                 : mouse({9, 5}, MouseButton::left, 0));
            check(!page.router, "a handler may destroy the router");
        }
}

void test_overlay() {
    for (const bool by_touch : {false, true}) {
        Page page;
        Spy* popover = add<Spy>(page.root, {100, 50, 100, 100});
        Spy* under = add<Spy>(page.root, {0, 0, 400, 200});
        int dismissed = 0;
        popover->on_overlay_dismissed = [&] { ++dismissed; };
        const auto tap = [&](Point at) {
            page.router->pointer_down(by_touch ? touch(0, at) : mouse(at, MouseButton::left, 1));
            page.router->pointer_up(by_touch ? touch(0, at) : mouse(at, MouseButton::left, 0));
        };
        popover->set_overlay_consumes_outside_click(true);
        popover->claim_overlay();
        tap({120, 70});
        check(popover->downs == 1 && under->downs == 0 && dismissed == 0,
              "a press inside an overlay reaches it, not the view drawn later");
        tap({10, 10});
        check(dismissed == 1 && under->downs == 0, "a press outside only dismisses it");
        tap({10, 10});
        check(under->downs == 1, "and the next one reaches the view");

        popover->claim_overlay();
        check(page.router->key("Escape", true, false, 0) == PluginKeyDisposition::consumed &&
                  dismissed == 2, "Escape dismisses it");
    }
}

void test_keys_and_text() {
    Page page;
    TextEditor* field = add<TextEditor>(page.root, {0, 0, 200, 40});
    Spy* knob = add<Spy>(page.root, {200, 0, 200, 40});
    check(!page.router->text("x") &&
              page.router->key(" ", true, false, 0) == PluginKeyDisposition::forward_to_host,
          "with nothing focused the page keeps its keys");

    page.router->pointer_down(mouse({20, 20}, MouseButton::left, 1));
    page.router->pointer_up(mouse({20, 20}, MouseButton::left, 0));
    check(page.router->key("h", true, false, 0) == PluginKeyDisposition::insert_as_text &&
              page.router->key("\u00e9", true, false, 0) == PluginKeyDisposition::insert_as_text &&
              field->text().empty(), "a character is left for the browser to turn into text");
    check(page.router->text("h\u00e9llo") && field->text() == "h\u00e9llo", "and arrives as text");
    check(page.router->key("Backspace", true, false, 0) == PluginKeyDisposition::consumed &&
              field->text() == "h\u00e9ll", "an editing key is consumed");
    check(page.router->key("F5", true, false, 0) == PluginKeyDisposition::forward_to_host &&
              page.router->key("Dead", true, false, 0) == PluginKeyDisposition::forward_to_host,
          "a key that is no text goes to the page");
    check(page.router->key("a", true, false, modifier_flags(false, false, false, true, true)) ==
                  PluginKeyDisposition::consumed && page.router->text("z") && field->text() == "z",
          "Command-A selects everything");

    page.router->pointer_down(mouse({250, 20}, MouseButton::left, 1));
    page.router->key("Shift", true, false, kModShift);
    check(knob->modifiers == kModShift, "a pressed view hears Shift go down");
    check(!page.router->text("x"), "a view that takes no text gets none");
    page.router->blur();
    check(knob->cancels == 1 && knob->modifiers == 0,
          "losing the page cancels the press and the held keys");
}

void test_composition() {
    Page page;
    TextEditor* first = add<TextEditor>(page.root, {0, 0, 200, 40});
    TextEditor* second = add<TextEditor>(page.root, {200, 0, 200, 40});
    page.router->compose_begin();
    page.router->compose("x");
    page.router->compose_end("x");
    check(first->text().empty(), "with nothing focused a composition writes nothing");

    transfer_input_focus(page.root, first);
    check(page.router->text_target().view == first, "text goes to the focused editor");
    page.router->compose_begin();
    page.router->compose("k");
    page.router->compose("\u304b");
    check(first->text() == "\u304b" && first->has_marked_text(), "a composition is marked");
    page.router->compose_end("\u304b");
    check(first->text() == "\u304b" && !first->has_marked_text(), "and committed once");

    page.router->compose_begin();
    page.router->compose("n");
    transfer_input_focus(page.root, second);
    const auto target = page.router->text_target();
    check(target.view == second && target.composition_ended && !first->has_marked_text(),
          "moving the focus ends it");
    page.router->compose_end("n");
    check(first->text() == "\u304bn" && second->text().empty(), "and its text stays where it was");

    transfer_input_focus(page.root, first);
    page.router->compose_begin();
    page.router->compose("a");
    transfer_input_focus(page.root, second);
    page.router->compose("ab");
    check(first->text() == "\u304bna" && second->text().empty(),
          "an update after the focus moved goes nowhere");
    check(page.router->text_target().composition_ended && !page.router->text_target().composition_ended,
          "and the end it noticed is reported once");

    transfer_input_focus(page.root, first);
    page.router->compose_begin();
    transfer_input_focus(page.root, second);
    page.router->compose("x");
    page.router->compose_begin();
    check(!page.router->text_target().composition_ended, "a new composition is not stopped for it");
    page.router->compose_end("");

    second->input_filter = [](std::string_view text) {
        return text == "ok" ? std::string(text) : std::string();
    };
    page.router->compose_begin();
    page.router->compose("ok");
    page.router->compose_end("no");
    check(second->text().empty(), "a result the editor refuses leaves nothing behind");
}

} // namespace

int main() {
    test_translation();
    test_mouse();
    test_clicks();
    test_second_button();
    test_touch();
    test_pen_with_touch();
    test_gesture();
    test_pen_buttons();
    test_teardown();
    test_overlay();
    test_keys_and_text();
    test_composition();
    if (failures == 0)
        std::printf("browser input routing: all checks passed\n");
    return failures == 0 ? 0 : 1;
}
