// What a DAW's window shows of an X11 plug-in editor: every check reads pixels
// back from the X server, so it needs a GPU that can present to an X window.
// Mesa's lavapipe can, under xvfb-run. The executable exits 77 (skipped)
// without one.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/headless_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/screenshot_compare.hpp>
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

FRAMEWORK_TEST(x11_pixels_the_editor_shows_inside_the_daws_window) {
    Editor editor(shared_display);
    const auto& daw = editor.daw;
    CHECK(daw.shows(150, 110, kRed));
    // The quad's edges, one pixel to either side.
    CHECK(daw.shows(100, 75, kRed));
    CHECK(daw.shows(199, 149, kRed));
    CHECK(daw.shows(99, 110, kEditor));
    CHECK(daw.shows(200, 110, kEditor));
    CHECK(daw.shows(150, 74, kEditor));
    CHECK(daw.shows(150, 150, kEditor));
    // The editor ends where its size does; the DAW's own window goes on.
    CHECK(daw.shows(0, 0, kEditor));
    CHECK(daw.shows(399, 299, kEditor));
    CHECK(daw.shows(400, 150, kDaw));
    CHECK(daw.shows(200, 300, kDaw));
    CHECK(daw.shows(-1, 150, kDaw));
}

FRAMEWORK_TEST(x11_pixels_a_click_shows_on_the_next_tick) {
    Editor editor(shared_display);
    CHECK(editor.daw.shows(150, 110, kRed));
    editor.quad->on_click = [&] {
        editor.quad->color = kBlue;
        editor.quad->request_repaint();
    };
    editor.tick();
    int x = 0, y = 0;
    Window child = None;
    XTranslateCoordinates(shared_display, editor.daw.frame, DefaultRootWindow(shared_display),
                          150, 110, &x, &y, &child);
    XTestFakeMotionEvent(shared_display, DefaultScreen(shared_display), x, y, CurrentTime);
    XTestFakeButtonEvent(shared_display, 1, True, CurrentTime);
    XTestFakeButtonEvent(shared_display, 1, False, CurrentTime);
    XSync(shared_display, False);
    for (int i = 0; i < 20 && editor.quad->color == kRed; ++i) {
        editor.host->pump_x_events();
        usleep(4000);
    }
    CHECK(editor.quad->color == kBlue);
    editor.tick();
    CHECK(editor.daw.shows(150, 110, kBlue));
    CHECK(editor.daw.shows(99, 110, kEditor));
}

FRAMEWORK_TEST(x11_pixels_a_larger_editor_fills_its_new_size) {
    Editor editor(shared_display);
    editor.add({450, 310, 40, 30}, kYellow);
    CHECK(editor.daw.shows(150, 110, kRed));
    CHECK(editor.daw.shows(470, 325, kDaw));
    editor.host->set_size(500, 350);
    editor.host->pump_x_events();
    editor.tick();
    CHECK(editor.daw.shows(470, 325, kYellow));
    CHECK(editor.daw.shows(499, 349, kEditor));
    CHECK(editor.daw.shows(500, 325, kDaw));
    CHECK(editor.daw.shows(150, 110, kRed));
}

FRAMEWORK_TEST(x11_pixels_a_design_viewport_is_drawn_at_the_windows_size) {
    Editor editor(shared_display);
    // Under a design viewport the host lays the tree out before it paints, so
    // the quad needs a layout style: bounds alone would be replaced.
    editor.quad->set_position(vellum::view::View::Position::absolute);
    editor.quad->set_left(50);
    editor.quad->set_top(50);
    editor.quad->flex().preferred_width = 50;
    editor.quad->flex().preferred_height = 25;
    editor.host->set_design_viewport(200, 150);  // drawn at twice its size
    editor.host->pump_x_events();
    editor.tick();
    CHECK(editor.daw.shows(150, 125, kRed));
    CHECK(editor.daw.shows(103, 103, kRed));
    CHECK(editor.daw.shows(196, 146, kRed));
    CHECK(editor.daw.shows(96, 125, kEditor));
    CHECK(editor.daw.shows(204, 125, kEditor));
}

using State = PluginViewHost::GpuSurfaceState;

// As after a driver reset or update.
void lose_gpu(PluginViewHost& host) {
    auto* gpu = host.gpu_surface();
    CHECK(gpu != nullptr);
    if (gpu)
        static_cast<wgpu::Device*>(gpu->dawn_device_handle())
            ->ForceLoss(wgpu::DeviceLostReason::Unknown, "a test lost it");
}

template <class Done> bool tick_until(Editor& editor, Done done) {
    for (int i = 0; i < 1000; ++i) {
        if (done()) return true;
        editor.tick();
        usleep(5000);
    }
    return done();
}

// Draws through a blurred layer, whose target the GPU cache keeps between frames.
struct Glow : vellum::view::View {
    void paint(vellum::canvas::Canvas& canvas) override {
        canvas.save_layer(0, 0, bounds().width, bounds().height, 1.0f, 8.0f);
        canvas.set_fill_color(Color::hex(kYellow));
        canvas.fill_rect(0, 0, bounds().width, bounds().height);
        canvas.restore();
    }
};

// Shows the glow and returns what the caches hold with it.
PluginViewHost::GpuCacheUsage fill_caches(Editor& editor) {
    auto glow = std::make_unique<Glow>();
    glow->set_bounds({250, 150, 120, 120});
    editor.root.add_child(std::move(glow));
    editor.root.request_repaint();
    editor.tick();
    CHECK(editor.daw.shows(310, 210, kYellow));
    const auto usage = editor.host->gpu_cache_usage();
    CHECK(usage.purgeable > 0);
    return usage;
}

FRAMEWORK_TEST(x11_pixels_a_hidden_editor_gives_its_gpu_caches_back) {
    Editor editor(shared_display);
    const auto shown = fill_caches(editor);
    editor.host->release_gpu_caches();
    const auto hidden = editor.host->gpu_cache_usage();
    CHECK(hidden.purgeable == 0);
    CHECK(hidden.budgeted < shown.budgeted);

    // Shown again, it draws from its kept surfaces.
    editor.quad->color = kBlue;
    editor.quad->request_repaint();
    editor.tick();
    CHECK(editor.daw.shows(150, 110, kBlue));
    CHECK(editor.daw.shows(310, 210, kYellow));
}

// The GPU may still be drawing the last frame, so this can take some ticks.
void check_caches_come_back(Editor& editor, const PluginViewHost::GpuCacheUsage& shown) {
    CHECK(tick_until(editor, [&] {
        const auto usage = editor.host->gpu_cache_usage();
        return usage.purgeable == 0 && usage.budgeted < shown.budgeted;
    }));
    for (int i = 0; i < 40; ++i) {
        editor.tick();
        usleep(5000);
    }
    // By now the last frame is done, and nothing of it may be left to free.
    const auto left = editor.host->gpu_cache_usage();
    editor.host->release_gpu_caches();
    CHECK(left.purgeable == 0);
    CHECK(editor.host->gpu_cache_usage().budgeted == left.budgeted);
}

void hide_and_show(Editor& editor, Window hidden) {
    const auto shown = fill_caches(editor);
    XUnmapWindow(shared_display, hidden);
    XSync(shared_display, False);
    // Its content keeps changing, as an animation's does.
    for (int i = 0; i < 90; ++i) {
        editor.quad->color = i % 2 ? kRed : kBlue;
        editor.quad->request_repaint();
        editor.tick();
    }
    check_caches_come_back(editor, shown);
    // A plug-in may ask for a frame although nobody sees it.
    editor.host->present_first_frame();
    check_caches_come_back(editor, shown);

    editor.quad->color = kBlue;
    editor.quad->request_repaint();
    editor.tick();
    XMapWindow(shared_display, hidden);
    XSync(shared_display, False);
    editor.tick();
    CHECK(editor.daw.shows(150, 110, kBlue));
    CHECK(editor.daw.shows(310, 210, kYellow));
}

FRAMEWORK_TEST(x11_pixels_a_daw_that_hides_its_window_gets_the_gpu_caches_back) {
    Editor editor(shared_display);
    hide_and_show(editor, editor.daw.window);
}

FRAMEWORK_TEST(x11_pixels_a_daw_that_hides_the_editor_gets_the_gpu_caches_back) {
    Editor editor(shared_display);
    hide_and_show(editor, static_cast<Window>(
                              reinterpret_cast<uintptr_t>(editor.host->native_handle())));
}

FRAMEWORK_TEST(x11_pixels_a_detached_editor_gives_its_gpu_caches_back) {
    Editor editor(shared_display);
    const auto shown = fill_caches(editor);
    editor.host->detach();
    // The plug-in may have stopped its timer, so no tick can be needed.
    const auto usage = editor.host->gpu_cache_usage();
    CHECK(usage.purgeable == 0);
    CHECK(usage.budgeted < shown.budgeted);
    editor.quad->color = kBlue;
    editor.host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(editor.daw.frame)));
    editor.tick();
    CHECK(editor.daw.shows(150, 110, kBlue));
    CHECK(editor.daw.shows(310, 210, kYellow));
}

FRAMEWORK_TEST(x11_pixels_measure_release_right_after_a_frame) {
    for (const bool large : {false, true}) for (int round = 0; round < 5; ++round) {
        Editor editor(shared_display);
        auto glow = std::make_unique<Glow>();
        if (large) glow->set_bounds({0, 0, 400, 300}); else glow->set_bounds({250, 150, 120, 120});
        editor.root.add_child(std::move(glow));
        editor.root.request_repaint();
        for (int i = 0; i < 5; ++i) { editor.root.request_repaint(); editor.tick(); usleep(16000); }
        usleep(300000);
        const auto shown = editor.host->gpu_cache_usage();
        editor.root.request_repaint();
        editor.tick();
        const auto busy = editor.host->gpu_cache_usage();
        editor.host->release_gpu_caches();
        const auto once = editor.host->gpu_cache_usage();
        usleep(500000);
        const auto waited = editor.host->gpu_cache_usage();
        editor.host->release_gpu_caches();
        const auto twice = editor.host->gpu_cache_usage();
        std::fprintf(stderr, "MEASURE large=%d round=%d shown=%zu/%zu after-frame=%zu/%zu released=%zu/%zu waited=%zu/%zu again=%zu/%zu\n",
            large, round, shown.budgeted, shown.purgeable, busy.budgeted, busy.purgeable, once.budgeted, once.purgeable,
            waited.budgeted, waited.purgeable, twice.budgeted, twice.purgeable);
    }
}

// CLAP hides an editor by a call and leaves its window mapped, and the DAW may
// stop the timer at the same moment. What the last frame still uses stays then,
// and a second call frees it without a tick or a frame.
FRAMEWORK_TEST(x11_pixels_a_second_release_frees_what_the_last_frame_still_used) {
    Editor editor(shared_display);
    fill_caches(editor);
    editor.quad->color = kBlue;
    editor.quad->request_repaint();
    editor.tick();
    editor.host->release_gpu_caches();
    usleep(500000);
    editor.host->release_gpu_caches();
    const auto left = editor.host->gpu_cache_usage();
    CHECK(left.purgeable == 0);
    // Nothing more can go, so the second call was enough.
    usleep(100000);
    editor.host->release_gpu_caches();
    CHECK(editor.host->gpu_cache_usage().budgeted == left.budgeted);
}

FRAMEWORK_TEST(x11_pixels_releasing_the_caches_of_a_lost_gpu_does_not_stop_its_replacement) {
    Editor editor(shared_display);
    fill_caches(editor);
    lose_gpu(*editor.host);
    editor.host->release_gpu_caches();
    editor.quad->color = kBlue;
    editor.quad->request_repaint();
    CHECK(tick_until(editor, [&] { return editor.daw.shows(150, 110, kBlue); }));
}

FRAMEWORK_TEST(x11_pixels_a_capture_holds_the_current_frame) {
    Editor editor(shared_display);
    CHECK(editor.daw.shows(150, 110, kRed));
    editor.quad->color = kBlue;  // not painted yet
    const auto png = editor.host->capture_back_buffer_png();

    vellum::render::HeadlessSurface::Rgba expected{{}, 400, 300};
    for (int y = 0; y < 300; ++y)
        for (int x = 0; x < 400; ++x) {
            const bool quad = x >= 100 && x < 200 && y >= 75 && y < 150;
            const std::uint32_t color = quad ? kBlue : kEditor;
            for (const int shift : {16, 8, 0})
                expected.pixels.push_back(static_cast<std::uint8_t>(color >> shift));
            expected.pixels.push_back(255);
        }
    const auto result = vellum::view::compare_screenshots(
        png, vellum::render::HeadlessSurface::encode_png(expected), 2);
    CHECK(result.valid);
    CHECK(result.similarity == 1.0f);
    // The capture shows the frame that it returns.
    CHECK(editor.daw.shows(150, 110, kBlue));

    lose_gpu(*editor.host);
    editor.host->capture_back_buffer_png();
    CHECK(tick_until(editor, [&] { return !editor.host->capture_back_buffer_png().empty(); }));
}

FRAMEWORK_TEST(x11_pixels_a_lost_gpu_is_replaced_while_nothing_new_is_shown) {
    Editor editor(shared_display);
    CHECK(editor.daw.shows(150, 110, kRed));
    std::vector<State> states;
    const auto subscription = editor.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) { states.push_back(status.state); });
    states.clear();
    lose_gpu(*editor.host);
    CHECK(tick_until(editor, [&] { return states.size() >= 2; }));
    CHECK((states == std::vector<State>{State::pending, State::ready}));
    CHECK(editor.daw.shows(150, 110, kRed));
    editor.quad->color = kBlue;
    editor.quad->request_repaint();
    editor.tick();
    CHECK(editor.daw.shows(150, 110, kBlue));
    CHECK(editor.daw.shows(99, 110, kEditor));
}

FRAMEWORK_TEST(x11_pixels_a_gpu_lost_again_and_again_is_given_up_until_a_resize) {
    Editor editor(shared_display);
    int made = 0;
    const auto subscription = editor.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) {
            made += status.state == State::ready;
        });
    made = 0;
    CHECK(tick_until(editor, [&] {
        if (editor.host->is_gpu_backed()) lose_gpu(*editor.host);
        return editor.host->gpu_surface_state() == State::unavailable;
    }));
    CHECK(made == 3);
    for (int i = 0; i < 20; ++i) editor.tick();
    CHECK(made == 3);
    editor.add({450, 310, 40, 30}, kYellow);
    editor.host->set_size(500, 350);
    CHECK(made == 4);
    editor.tick();
    CHECK(editor.daw.shows(470, 325, kYellow));
    CHECK(editor.daw.shows(150, 110, kRed));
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
