// What a DAW's window shows of an X11 plug-in editor: every check reads pixels
// back from the X server, so it needs a GPU that can present to an X window.
// Mesa's lavapipe can, under xvfb-run. The executable exits 77 (skipped)
// without one.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <vellum/render/gpu_loss.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/text_editor.hpp>
#include <chrono>
#include <vellum/view/view.hpp>

#include "webgpu/webgpu_cpp.h"  // before Xlib, whose macros break its names

#include "x11_display.hpp"
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>
#include <unistd.h>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <vector>

namespace {

using vellum::canvas::Color;
using vellum::render::SkiaSurface;
using vellum::view::PluginViewHost;

constexpr std::uint32_t kDaw = 0x206040;
constexpr std::uint32_t kEditor = 0x102030;
constexpr std::uint32_t kRed = 0xE02010;
constexpr std::uint32_t kBlue = 0x1040F0;
constexpr std::uint32_t kYellow = 0xF0D020;

struct Quad : vellum::view::View {
    std::uint32_t color = kRed;
    void paint(vellum::canvas::Canvas& canvas) override {
        canvas.set_fill_color(Color::hex(color));
        canvas.fill_rect(0, 0, bounds().width, bounds().height);
    }
};

// A DAW window on this test's own connection, with the editor's parent at
// (60, 40) in it. The parent is larger than the editor, so a resize has room.
class Daw {
public:
    explicit Daw(Display* display) : display_(display) {
        window = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0, 640, 480, 0, 0,
                                     kDaw);
        XMapWindow(display, window);
        frame = XCreateSimpleWindow(display, window, 60, 40, 560, 420, 0, 0, kDaw);
        XMapWindow(display, frame);
        XSync(display, False);
    }
    ~Daw() {
        XDestroyWindow(display_, window);
        XSync(display_, False);
    }

    // The colour the DAW's window shows at a point of the editor.
    std::uint32_t at(int x, int y) const {
        XImage* image = XGetImage(display_, window, 60 + x, 40 + y, 1, 1, AllPlanes, ZPixmap);
        if (!image) return 0xFFFFFFFF;
        const auto pixel = static_cast<std::uint32_t>(XGetPixel(image, 0, 0)) & 0xFFFFFF;
        XDestroyImage(image);
        return pixel;
    }

    // Presenting is asynchronous: wait up to two seconds for the colour.
    bool shows(int x, int y, std::uint32_t expected) const {
        std::uint32_t seen = 0;
        for (int i = 0; i < 200; ++i) {
            seen = at(x, y);
            if (similar(seen, expected)) return true;
            usleep(10000);
        }
        std::fprintf(stderr, "  at %d,%d: #%06X, expected #%06X\n", x, y, seen, expected);
        return false;
    }

    Window window = 0;
    Window frame = 0;

private:
    static bool similar(std::uint32_t a, std::uint32_t b) {
        for (int shift = 0; shift < 24; shift += 8)
            if (std::abs(static_cast<int>((a >> shift) & 0xFF) -
                         static_cast<int>((b >> shift) & 0xFF)) > 2)
                return false;
        return true;
    }
    Display* display_;
};

Display* shared_display = nullptr;

struct Editor {
    explicit Editor(Display* display) : daw(display) {
        root.set_bounds({0, 0, 400, 300});
        quad = add({100, 75, 100, 75}, kRed);
        PluginViewHost::Options options;
        options.size = {400, 300};
        options.background_rgb = kEditor;
        host = PluginViewHost::create(root, options);
        host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(daw.frame)));
        CHECK(host->is_gpu_backed());
        CHECK(host->present_first_frame());
    }
    Quad* add(vellum::view::Rect bounds, std::uint32_t color) {
        auto view = std::make_unique<Quad>();
        view->set_bounds(bounds);
        view->color = color;
        auto* raw = view.get();
        root.add_child(std::move(view));
        return raw;
    }
    // One tick of the plug-in's timer.
    void tick() { host->advance_frame(now += 1.0 / 60.0); }

    Daw daw;
    vellum::view::View root;
    Quad* quad = nullptr;
    std::unique_ptr<PluginViewHost> host;
    double now = 1.0;
};

FRAMEWORK_TEST(zz_first_text_timing) {
    using clock = std::chrono::steady_clock;
    for (int round = 0; round < 2; ++round) {
        auto t0 = clock::now();
        Editor editor(shared_display);
        auto ms = [](clock::duration d) { return std::chrono::duration<double, std::milli>(d).count(); };
        std::printf("TIMING round %d open %.1f\n", round, ms(clock::now() - t0));
        auto frames = [&](const char* what, int n) {
            std::printf("TIMING round %d %s", round, what);
            for (int i = 0; i < n; ++i) {
                editor.root.request_repaint();
                auto a = clock::now(); editor.tick(); std::printf(" %.1f", ms(clock::now() - a));
                usleep(16000);
            }
            std::printf("\n");
        };
        frames("shapes", 6);
        auto text = std::make_unique<vellum::view::TextEditor>();
        text->set_bounds({20, 200, 300, 40});
        text->set_text("Hello first text");
        editor.root.add_child(std::move(text));
        frames("text", 8);
    }
    std::fflush(stdout);
}

}  // namespace

int main(int argc, char** argv) {
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("the GPU is off for this control");
    shared_display = framework_test::open_x_display();
    if (!shared_display)
        return framework_test::gpu_unavailable("no X display (run under xvfb-run)");
    int event = 0, error = 0, major = 0, minor = 0;
    if (!XTestQueryExtension(shared_display, &event, &error, &major, &minor))
        return framework_test::gpu_unavailable("the X server has no XTest extension");
    {
        vellum::view::View root;
        PluginViewHost::Options options;
        options.size = {64, 64};
        if (!PluginViewHost::create(root, options)->is_gpu_backed())
            return framework_test::gpu_unavailable("no GPU presents to this X server");
    }
    return framework_test::run_all(argc, argv);
}
