// An editor in a browser window, for window_host_test.py to drive.

#include <vellum/web/browser_window_host.hpp>

#include <vellum/canvas/canvas.hpp>
#include <vellum/events/main_thread_dispatcher.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/theme.hpp>
#include <vellum/view/window_host.hpp>

#include <emscripten/emscripten.h>
#include <emscripten/stack.h>
#include <malloc.h>

#include <cstdio>
#include <exception>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

using namespace vellum;
using namespace vellum::view;

namespace {

/// Bytes left behind by `times` calls that each throw, or -1 if one did not. The
/// first calls fill caches and are not counted.
template <typename Call>
int bytes_left_by_errors(int times, Call call) {
    std::size_t before = 0;
    for (int i = -10; i < times; ++i) {
        if (i == 0) before = mallinfo().uordblks;
        try {
            call();
            return -1;
        } catch (const std::exception&) {
        }
    }
    return static_cast<int>(mallinfo().uordblks - before);
}

/// Runs once, where a test asks for it.
struct Hook {
    std::function<void()> call;
    void run() {
        if (const auto once = std::exchange(call, nullptr))
            once();
    }
};

/// The root, which hears when the window lays it out at another size.
class Ground : public View {
public:
    void on_resized() override {
        View::on_resized();
        when_resized.run();
    }
    Hook when_resized;
};

/// Blue, or green once pressed.
class Lamp : public View {
public:
    void on_mouse_down(Point) override {
        lit = !lit;
        request_repaint();
    }
    void paint(canvas::Canvas& canvas) override {
        ++paints;
        when_painted.run();
        if (failing_recordings > 0) {
            recording_leak = bytes_left_by_errors(failing_recordings, [&] {
                canvas.record_scene(10, 10, [](canvas::Canvas& recorded) {
                    recorded.fill_rect(0, 0, 5, 5);
                    throw std::runtime_error("paint");
                });
            });
            failing_recordings = 0;
        }
        canvas.set_fill_color(lit ? canvas::Color::rgba8(0, 200, 0) : canvas::Color::rgba8(0, 0, 200));
        canvas.fill_rect(0, 0, bounds().width, bounds().height);
        if (repaint_while_painting > 0 && repaint_while_painting--)
            request_repaint();
    }
    bool lit = false;
    int paints = 0;
    int repaint_while_painting = 0;
    int failing_recordings = 0;
    int recording_leak = -1;
    Hook when_painted;
};

struct Editor {
    Ground root;
    Lamp* lamp;
    std::unique_ptr<WindowHost> window;
};

std::unique_ptr<Editor> editor;
std::string seen;

void place(View& root, std::unique_ptr<View> view, Rect at) {
    view->set_position(View::Position::absolute);
    view->set_left(at.x);
    view->set_top(at.y);
    view->flex().preferred_width = at.width;
    view->flex().preferred_height = at.height;
    root.add_child(std::move(view));
}

/// Destroys the window but not the tree, and overwrites what it leaves in
/// memory, so that a later use shows.
void drop_window() {
    static std::vector<std::vector<unsigned char>> rubble;
    editor->window.reset();
    rubble.clear();
    for (std::size_t size = 16; size <= 4096; size += 16)
        for (int i = 0; i < 4; ++i)
            rubble.emplace_back(size, 0xFF);
}

const char* hold(const std::string& text) {
    static std::string held;
    held = text;
    return held.c_str();
}

} // namespace

extern "C" {

/// Exported by vellum_add_web_editor, which also packs the asset.
int host_asset_bytes(const char* path) {
    std::FILE* file = std::fopen(path, "rb");
    if (!file)
        return -1;
    std::fseek(file, 0, SEEK_END);
    const long size = std::ftell(file);
    std::fclose(file);
    return static_cast<int>(size);
}

EMSCRIPTEN_KEEPALIVE int host_stack_bytes() {
    return static_cast<int>(emscripten_stack_get_base() - emscripten_stack_get_end());
}

/// Whether a theme could be read, or the error reading it threw.
EMSCRIPTEN_KEEPALIVE const char* host_read_theme(const char* json) {
    try {
        Theme::from_json(json);
        return hold("read");
    } catch (const std::exception&) {
        return hold("error");
    }
}

EMSCRIPTEN_KEEPALIVE int host_theme_leak(const char* json, int times) {
    return bytes_left_by_errors(times, [&] { Theme::from_json(json); });
}

EMSCRIPTEN_KEEPALIVE void host_fail_recordings(int times) {
    editor->lamp->failing_recordings = times;
    editor->lamp->request_repaint();
}
EMSCRIPTEN_KEEPALIVE int host_recording_leak() { return editor->lamp->recording_leak; }

EMSCRIPTEN_KEEPALIVE int host_open(const char* selector) {
    vellum::web::install_browser_window_host(selector);
    auto next = std::make_unique<Editor>();
    auto lamp = std::make_unique<Lamp>();
    next->lamp = lamp.get();
    place(next->root, std::move(lamp), {0, 0, 50, 50});
    place(next->root, std::make_unique<TextEditor>(), {60, 0, 80, 20});
    WindowOptions options;
    options.background_rgb = 0xC80000;
    next->window = WindowHost::create(next->root, options);
    if (!next->window)
        return 0;
    next->window->set_resize_callback([](uint32_t width, uint32_t height) {
        seen += "size " + std::to_string(width) + "x" + std::to_string(height) + ";";
    });
    next->window->set_close_callback([] {
        seen += "closed;";
        editor.reset();
    });
    editor = std::move(next);
    editor->window->run_event_loop();
    return 1;
}

EMSCRIPTEN_KEEPALIVE int host_has_window() { return editor->window != nullptr; }
EMSCRIPTEN_KEEPALIVE void host_drop_window() { drop_window(); }
EMSCRIPTEN_KEEPALIVE void host_drop_window_when_resized() { editor->root.when_resized.call = drop_window; }
EMSCRIPTEN_KEEPALIVE void host_drop_window_when_painted() {
    editor->lamp->when_painted.call = drop_window;
}
/// Asks the tree for a repaint. Whether the tree still knows a window.
EMSCRIPTEN_KEEPALIVE int host_repaint_tree() {
    editor->lamp->request_repaint();
    return editor->root.window_host() != nullptr || editor->lamp->window_host() != nullptr;
}
/// Whether an error thrown while painting for a capture reaches the caller.
EMSCRIPTEN_KEEPALIVE int host_fail_capture() {
    editor->lamp->when_painted.call = [] { throw std::runtime_error("paint"); };
    try {
        editor->window->capture_back_buffer_png();
        return 0;
    } catch (const std::runtime_error&) {
        return 1;
    }
}

/// Whether a second window can open while the first is there.
EMSCRIPTEN_KEEPALIVE int host_open_second(const char* selector) {
    vellum::web::install_browser_window_host(selector);
    View root;
    return WindowHost::create(root, WindowOptions{}) != nullptr;
}

EMSCRIPTEN_KEEPALIVE int host_is_open() { return editor != nullptr; }
EMSCRIPTEN_KEEPALIVE void host_close() { editor->window->request_close(); }
EMSCRIPTEN_KEEPALIVE void host_drop() { editor.reset(); }
EMSCRIPTEN_KEEPALIVE void host_show(int visible) {
    visible ? editor->window->show() : editor->window->hide();
}
EMSCRIPTEN_KEEPALIVE int host_paints() { return editor->lamp->paints; }
EMSCRIPTEN_KEEPALIVE int host_has_gpu() { return editor->window->is_gpu_backed(); }
EMSCRIPTEN_KEEPALIVE void host_animate(int on) { editor->lamp->set_continuous_repaint(on != 0); }
EMSCRIPTEN_KEEPALIVE void host_repaint_while_painting(int times) {
    editor->lamp->repaint_while_painting = times;
    editor->window->repaint();
}
EMSCRIPTEN_KEEPALIVE void host_design(float width, float height) {
    editor->window->set_design_viewport(width, height);
}
EMSCRIPTEN_KEEPALIVE const char* host_root_size() {
    const Rect box = editor->root.bounds();
    char text[64];
    std::snprintf(text, sizeof text, "%gx%g", box.width, box.height);
    return hold(text);
}
EMSCRIPTEN_KEEPALIVE int host_capture_bytes() {
    return static_cast<int>(editor->window->capture_back_buffer_png().size());
}
EMSCRIPTEN_KEEPALIVE int host_post(const char* name, int delay_ms) {
    const auto task = [text = std::string(name) + ";"] { seen += text; };
    return delay_ms ? events::MainThreadDispatcher::call_async_after(task, delay_ms)
                    : events::MainThreadDispatcher::call_async(task);
}
/// Closes with a task waiting that drops the window, and one behind it.
EMSCRIPTEN_KEEPALIVE void host_close_dropping() {
    events::MainThreadDispatcher::call_async([] { editor.reset(); });
    events::MainThreadDispatcher::call_async([] { seen += "behind;"; });
    editor->window->request_close();
}
/// Closes, with a task waiting that closes too, a window that outlives it.
EMSCRIPTEN_KEEPALIVE void host_close_twice() {
    editor->window->set_close_callback([] { seen += "closed;"; });
    events::MainThreadDispatcher::call_async([] { editor->window->request_close(); });
    editor->window->request_close();
}
/// Closes a window whose close callback closes it as well, a few times at most.
EMSCRIPTEN_KEEPALIVE void host_close_in_callback() {
    editor->window->set_close_callback([] {
        static int depth = 0;
        seen += "closed;";
        if (++depth < 4)
            editor->window->request_close();
        --depth;
    });
    editor->window->request_close();
}
EMSCRIPTEN_KEEPALIVE void host_idle(int on) {
    editor->window->set_idle_callback(on ? [] {} : std::function<void()>());
}
EMSCRIPTEN_KEEPALIVE int host_has_dispatcher() { return events::MainThreadDispatcher::has_backend(); }
EMSCRIPTEN_KEEPALIVE const char* host_seen() {
    const char* text = hold(seen);
    seen.clear();
    return text;
}

} // extern "C"
