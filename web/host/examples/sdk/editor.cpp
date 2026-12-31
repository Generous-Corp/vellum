#include <vellum/canvas/canvas.hpp>
#include <vellum/view/window_host.hpp>
#include <vellum/web/browser_window_host.hpp>

#include <memory>

namespace {

class Editor : public vellum::view::View {
public:
    void paint(vellum::canvas::Canvas& canvas) override {
        canvas.set_fill_color(vellum::canvas::Color::rgba8(0, 128, 200));
        canvas.fill_rect(0, 0, bounds().width, bounds().height);
        ++frames;
    }

    int frames = 0;
};

Editor editor;
std::unique_ptr<vellum::view::WindowHost> window;

} // namespace

extern "C" int open_editor() {
    vellum::web::install_browser_window_host("#editor");
    window = vellum::view::WindowHost::create(editor, {});
    if (!window || !window->is_gpu_backed())
        return 0;
    window->run_event_loop();
    return 1;
}

extern "C" int painted() {
    return editor.frames;
}

extern "C" int capture_size() {
    return window ? static_cast<int>(window->capture_png().size()) : 0;
}
