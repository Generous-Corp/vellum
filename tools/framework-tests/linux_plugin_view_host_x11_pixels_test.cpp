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
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include "webgpu/webgpu_cpp.h"  // before Xlib, whose macros break its names

#include "x11_display.hpp"
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>
#include <unistd.h>

#include <cmath>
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

// The menu starts below the field at y=42. Sample the highlighted first row
// at (96, 54), to the right of its text and outside the field.
void open_menu(Editor& editor) {
    auto combo = std::make_unique<vellum::view::ComboBox>();
    combo->set_items({"One", "Two"});
    combo->set_color("accent.primary", Color::hex(kYellow));
    combo->set_bounds({10, 16, 100, 24});
    combo->set_position(vellum::view::View::Position::absolute);
    combo->set_left(10);
    combo->set_top(16);
    combo->flex().preferred_width = 100;
    combo->flex().preferred_height = 24;
    auto* field = combo.get();
    editor.root.add_child(std::move(combo));
    field->restore_open_state();
    CHECK(field->is_open());
}

void show_frame(Editor& editor) {
    CHECK(editor.host->present_first_frame());
    CHECK(editor.root.interaction().overlay_queue.empty());
}

FRAMEWORK_TEST(x11_pixels_a_dropdown_disappears_when_closed) {
    Editor editor(shared_display);
    CHECK(editor.daw.shows(96, 54, kEditor));
    open_menu(editor);
    show_frame(editor);
    CHECK(editor.daw.shows(96, 54, kYellow));
    vellum::view::ComboBox::close_active_popup(editor.root);
    show_frame(editor);
    CHECK(editor.daw.shows(96, 54, kEditor));
}

FRAMEWORK_TEST(x11_pixels_a_dropdown_follows_the_design_viewport) {
    Editor editor(shared_display);
    open_menu(editor);
    editor.host->set_design_viewport(160, 150);  // twice the size, 40 pixels from the left
    show_frame(editor);
    CHECK(editor.daw.shows(232, 108, kYellow));
    CHECK(editor.daw.shows(50, 108, kEditor));
    vellum::view::ComboBox::close_active_popup(editor.root);
    show_frame(editor);
    CHECK(editor.daw.shows(232, 108, kEditor));
}

FRAMEWORK_TEST(x11_pixels_only_the_editor_with_an_open_dropdown_shows_it) {
    Editor first(shared_display);
    Editor second(shared_display);
    // Keep both sample points visible to XGetImage.
    XMoveWindow(shared_display, second.daw.window, 300, 0);
    XSync(shared_display, False);
    open_menu(first);
    show_frame(first);
    CHECK(first.daw.shows(96, 54, kYellow));
    second.quad->color = kBlue;
    show_frame(second);
    CHECK(second.daw.shows(150, 110, kBlue));
    CHECK(second.daw.shows(96, 54, kEditor));
    CHECK(first.daw.shows(96, 54, kYellow));
}

FRAMEWORK_TEST(x11_pixels_each_frame_drains_its_dropdown_queue) {
    Editor editor(shared_display);
    open_menu(editor);
    for (int i = 0; i < 3; ++i) show_frame(editor);
    vellum::view::ComboBox::close_active_popup(editor.root);
    show_frame(editor);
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

FRAMEWORK_TEST(x11_pixels_scaled_window_surface_and_edges_agree) {
    Editor editor(shared_display);
    for (float scale : {1.0f, 1.25f, 1.5f, 2.0f}) {
        editor.host->set_size(201, 151);
        editor.host->set_scale_factor(scale);
        editor.host->pump_x_events();
        editor.tick();
        XWindowAttributes attributes{};
        CHECK(XGetWindowAttributes(shared_display, static_cast<Window>(
            reinterpret_cast<uintptr_t>(editor.host->native_handle())), &attributes));
        const int width = std::lround(201 * scale), height = std::lround(151 * scale);
        CHECK(attributes.width == width && attributes.height == height);
        CHECK(editor.host->gpu_surface()->width() == static_cast<unsigned>(width));
        CHECK(editor.host->gpu_surface()->height() == static_cast<unsigned>(height));
        CHECK(editor.daw.shows(100 * scale, 100 * scale, kRed));
        CHECK(editor.daw.shows(100 * scale - 1, 100 * scale, kEditor));
        CHECK(editor.daw.shows(200 * scale - 1, 100 * scale, kRed));
        CHECK(editor.daw.shows(200 * scale, 100 * scale, kEditor));
        CHECK(editor.daw.shows(width - 1, height - 1, kEditor));
        CHECK(editor.daw.shows(width, height - 1, kDaw));
    }
    // A native resize can have no integral logical size. Its last pixel still
    // belongs to both surfaces and is cleared, including at a half-pixel scale.
    editor.host->set_scale_factor(1.5f);
    editor.host->pump_x_events();
    XResizeWindow(shared_display, static_cast<Window>(
        reinterpret_cast<uintptr_t>(editor.host->native_handle())), 301, 227);
    XSync(shared_display, False);
    for (int i = 0; i < 20; ++i) { editor.host->pump_x_events(); usleep(4000); }
    editor.tick();
    CHECK(editor.host->gpu_surface()->width() == 301);
    CHECK(editor.host->gpu_surface()->height() == 227);
    CHECK(editor.daw.shows(300, 226, kEditor));
    CHECK(editor.daw.shows(301, 226, kDaw));
}

struct FineStripes : vellum::view::View {
    void paint(vellum::canvas::Canvas& canvas) override {
        for (int i = 0; i < 8; ++i) {
            canvas.set_fill_color(Color::hex(i % 2 ? 0xFFFFFF : 0x000000));
            canvas.fill_rect(i * 0.5f, 0, 0.5f, 8);
        }
    }
};

FRAMEWORK_TEST(x11_pixels_scale_two_resolves_half_unit_stripes) {
    Editor editor(shared_display);
    auto stripes = std::make_unique<FineStripes>();
    stripes->set_bounds({20, 20, 4, 8});
    editor.root.add_child(std::move(stripes));
    editor.host->set_size(201, 151);
    editor.host->set_scale_factor(2);
    editor.host->pump_x_events();
    editor.tick();
    // Eight separate columns cannot come from stretching a four-pixel image.
    for (int i = 0; i < 8; ++i)
        CHECK(editor.daw.shows(40 + i, 45, i % 2 ? 0xFFFFFF : 0x000000));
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

// The GPU rejects the work of every frame while this lives. An error raised
// while the views paint would not do: a frame answers for its own work only.
class RejectedFrames {
public:
    explicit RejectedFrames(PluginViewHost& host) {
        gpu = host.gpu_surface();
        const auto reject = [](bool accepted) {
            auto* device = static_cast<wgpu::Device*>(gpu->dawn_device_handle());
            auto* instance = static_cast<wgpu::Instance*>(gpu->dawn_instance_handle());
            device->InjectError(wgpu::ErrorType::Validation, "a test rejected this frame");
            instance->ProcessEvents();
            return accepted;
        };
        SkiaSurface::set_insert_outcome_hook_for_testing(reject);
    }
    ~RejectedFrames() {
        SkiaSurface::set_insert_outcome_hook_for_testing(nullptr);
    }

private:
    static inline vellum::render::GpuSurface* gpu = nullptr;
};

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

FRAMEWORK_TEST(x11_pixels_releasing_the_caches_of_a_lost_gpu_does_not_stop_its_replacement) {
    Editor editor(shared_display);
    fill_caches(editor);
    lose_gpu(*editor.host);
    editor.host->release_gpu_caches();
    editor.quad->color = kBlue;
    editor.quad->request_repaint();
    CHECK(tick_until(editor, [&] { return editor.daw.shows(150, 110, kBlue); }));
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

FRAMEWORK_TEST(x11_pixels_failed_frames_do_not_reset_gpu_loss_limit) {
    Editor editor(shared_display);
    const auto parent = editor.daw.frame;

    // Spend the first restart, then inject failed submissions. They must not
    // count as trusted output and reset the recovery budget. Reattach between
    // attempts to cancel the retry timer without creating a successful frame.
    lose_gpu(*editor.host);
    CHECK(editor.host->present_first_frame());
    CHECK(editor.host->is_gpu_backed());
    for (unsigned i = 0; i < vellum::render::GpuLossRecovery::frames_to_trust; ++i) {
        {
            const RejectedFrames rejected(*editor.host);
            CHECK(!editor.host->present_first_frame());
        }
        editor.host->detach();
        editor.host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(parent)));
    }

    // With the failed frames ignored, the third subsequent loss reaches the
    // three-restart limit and leaves the editor unavailable. Without the guard
    // above, the failed frames reset the counter and all three restarts pass.
    for (int loss = 0; loss < 3; ++loss) {
        lose_gpu(*editor.host);
        editor.host->present_first_frame();
        if (loss < 2) CHECK(editor.host->is_gpu_backed());
    }
    CHECK(!editor.host->is_gpu_backed());
}

FRAMEWORK_TEST(x11_pixels_resize_during_failed_gpu_replacement_is_deferred) {
    Editor editor(shared_display);
    bool resized = false;
    const auto subscription = editor.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) {
            if (status.state == State::unavailable && !resized) {
                resized = true;
                editor.host->set_size(420, 320);
            }
        });
    // The first replacement fails, then the resize requested by the observer
    // must retry after the failed release has finished.
    setenv("VELLUM_TEST_GPU_STARTS_FAIL", "2", 1);
    lose_gpu(*editor.host);
    CHECK(editor.host->present_first_frame());
    unsetenv("VELLUM_TEST_GPU_STARTS_FAIL");
    CHECK(resized);
    CHECK(editor.host->is_gpu_backed());
    CHECK(editor.host->gpu_surface() != nullptr);
    CHECK(editor.host->present_first_frame());
}

FRAMEWORK_TEST(x11_pixels_resize_during_restart_limit_is_deferred) {
    Editor editor(shared_display);
    bool resized = false;
    const auto subscription = editor.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) {
            if (status.state == State::unavailable && !resized) {
                resized = true;
                editor.host->set_size(420, 320);
            }
        });
    for (int loss = 0; loss < 4; ++loss) {
        lose_gpu(*editor.host);
        CHECK(editor.host->present_first_frame());
    }
    CHECK(resized);
    CHECK(editor.host->is_gpu_backed());
    CHECK(editor.host->gpu_surface() != nullptr);
    CHECK(editor.host->present_first_frame());
}

FRAMEWORK_TEST(x11_pixels_deferred_gpu_recovery_observer_may_close_editor) {
    Editor editor(shared_display);
    bool requested = false;
    const auto subscription = editor.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) {
            if (status.state == State::unavailable && !requested) {
                requested = true;
                editor.host->set_size(420, 320);
            } else if (status.state == State::ready && requested) {
                editor.host.reset();
            }
        });
    for (int loss = 0; loss < 4; ++loss) {
        lose_gpu(*editor.host);
        editor.host->present_first_frame();
        if (editor.host == nullptr) break;
    }
    CHECK(requested);
    CHECK(editor.host == nullptr);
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
