// A View tree on a canvas, for input_web_test.py to drive from a browser. The
// tree is laid out at 150 x 100 and shown at twice that size.

#include "../src/input_web.hpp"

#include <vellum/view/text_editor.hpp>

#include <emscripten/emscripten.h>

#include <cstdio>
#include <memory>
#include <string>
#include <vector>

using namespace vellum::view;
using namespace vellum::view::web;

namespace {

std::string events;

void note(const char* what, float a, float b) {
    char line[80];
    std::snprintf(line, sizeof line, "%s %g,%g;", what, a, b);
    events += line;
}

class Knob : public View {
public:
    Knob() {
        set_focusable(true);
        set_cursor(CursorStyle::grab);
    }
    void on_mouse_down(Point at) override { note("down", at.x, at.y); }
    void on_mouse_drag(Point at) override { note("drag", at.x, at.y); }
    void on_mouse_up(Point at) override { note("up", at.x, at.y); }
    void on_mouse_cancel(Point) override { events += "cancel;"; }
    void on_mouse_event(const MouseEvent& event) override {
        if (event.is_wheel)
            note("wheel", event.scroll_delta_x, event.scroll_delta_y);
        else
            View::on_mouse_event(event);
    }
};

// Notes the modifiers a paste comes with.
class Field : public TextEditor {
public:
    bool on_key_event(const KeyEvent& event) override {
        if (event.key == KeyCode::v && event.is_down)
            note("paste", event.modifiers, 0);
        return TextEditor::on_key_event(event);
    }
};

/// Calls of the placement callback left before it takes the page down.
int calls_to_destroy = 0;
bool destroy_on_resize = false;
RootPlacement placement();

struct Page;
extern std::unique_ptr<Page> page;

struct Page {
    View root;
    TextEditor* fields[2];
    Knob* knob;
    std::unique_ptr<WebInputRouter> router;
    std::unique_ptr<WebInputListeners> listeners;

    Page() {
        root.set_bounds({0, 0, 150, 100});
        for (int i = 0; i < 2; ++i) {
            auto field = std::make_unique<Field>();
            field->set_bounds({80.0f * i, 0, 70, 20});
            field->set_cursor(View::CursorStyle::text);
            fields[i] = field.get();
            root.add_child(std::move(field));
        }
        auto dial = std::make_unique<Knob>();
        dial->set_bounds({0, 30, 60, 60});
        knob = dial.get();
        root.add_child(std::move(dial));
        // Takes every chord it is offered, as an editor's own shortcuts would.
        root.on_global_key = [](const KeyEvent& event) {
            if (!event.is_down || !(event.modifiers & (kModCtrl | kModMeta)))
                return false;
            note("shortcut", static_cast<float>(event.key), event.modifiers);
            return true;
        };
        router = std::make_unique<WebInputRouter>(root, [] {});
        listeners = std::make_unique<WebInputListeners>(
            "#canvas", root, *router,
            [] {
                if (!page)
                    events += "late;";
                return placement();
            },
            [](CanvasBox box) {
                note("size", box.width, box.height);
                note("ratio", box.device_pixel_ratio, 0);
                if (destroy_on_resize) {
                    destroy_on_resize = false;
                    page.reset();
                }
            });
    }
};

std::unique_ptr<Page> page;

/// Overwrites what the page leaves in memory, so that a later use shows.
void drop_page() {
    static std::vector<std::vector<unsigned char>> rubble;
    page.reset();
    rubble.clear();
    for (std::size_t size = 16; size <= 4096; size += 16)
        for (int i = 0; i < 4; ++i)
            rubble.emplace_back(size, 0xFF);
}

RootPlacement placement() {
    if (calls_to_destroy && --calls_to_destroy == 0)
        drop_page();
    return {2, 0, 0};
}

const char* hold(std::string text) {
    static std::string held;
    held = std::move(text);
    return held.c_str();
}

} // namespace

extern "C" {

EMSCRIPTEN_KEEPALIVE void input_stop() { drop_page(); }

EMSCRIPTEN_KEEPALIVE void input_start() {
    page.reset();
    page = std::make_unique<Page>();
}

EMSCRIPTEN_KEEPALIVE void input_destroy_on_press() {
    page->knob->on_click = [] { drop_page(); };
}

EMSCRIPTEN_KEEPALIVE void input_destroy_on_placement(int calls) { calls_to_destroy = calls; }

EMSCRIPTEN_KEEPALIVE void input_destroy_on_resize() { destroy_on_resize = true; }

EMSCRIPTEN_KEEPALIVE int input_running() { return page != nullptr; }

/// What happened since the last call.
EMSCRIPTEN_KEEPALIVE const char* input_events() {
    std::string seen;
    seen.swap(events);
    return hold(seen);
}

EMSCRIPTEN_KEEPALIVE const char* input_text(int field) {
    const TextEditor& editor = *page->fields[field];
    return hold(editor.text() + (editor.has_marked_text() ? "*" : ""));
}

/// Focus given by the program rather than by a press. 2 is the knob.
EMSCRIPTEN_KEEPALIVE void input_focus_before_frame(int field) {
    View* const views[] = {page->fields[0], page->fields[1], page->knob};
    transfer_input_focus(page->root, views[field]);
}

EMSCRIPTEN_KEEPALIVE void input_focus(int field) {
    input_focus_before_frame(field);
    page->listeners->sync();
}

} // extern "C"
