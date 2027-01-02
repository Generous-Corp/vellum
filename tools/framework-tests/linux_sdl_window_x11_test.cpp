// The SDL window host on a real X server: it creates a mapped window of the
// requested size, follows a content-size request, and delivers a pointer click
// that the X server (not the test) generated through the XTest extension.
// Run it under Xvfb (`xvfb-run`); it exits 77 (skipped) without a display.
//
// The loop is driven from the host's idle callback, so every step runs on the
// UI thread between frames. A watchdog ends the process if the loop never
// returns.
//
// `--control` runs the same scenario with the two actions left out: no resize
// request and no injected click. It passes only if the window keeps its size
// and no click arrives. That proves the geometry and click readings can come
// back unchanged, so the main run's changes come from the host and not from
// the measurement.

#include "framework_test.hpp"

#include <vellum/view/sdl_window_host.hpp>
#include <vellum/view/view.hpp>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <thread>

#if defined(__linux__) && !defined(__ANDROID__)

#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>

#include "x11_display.hpp"

namespace {

namespace view = vellum::view;

bool g_control = false;

struct ClickProbe : view::View {
    int ups = 0;
    void on_mouse_up(view::Point) override { ++ups; }
};

struct Geometry {
    unsigned width = 0;
    unsigned height = 0;
    bool viewable = false;
    bool ok = false;
};

Geometry read_geometry(Display* display, Window window) {
    XSync(display, False);
    Geometry g;
    XWindowAttributes attributes{};
    if (XGetWindowAttributes(display, window, &attributes) == 0)
        return g;
    g.width = static_cast<unsigned>(attributes.width);
    g.height = static_cast<unsigned>(attributes.height);
    g.viewable = attributes.map_state == IsViewable;
    g.ok = true;
    return g;
}

// An "always on top" window asks the window manager for it with a message to the
// root window. There is no window manager here, so the test reads the message.
bool asked_to_stay_above(Display* display, Window window) {
    XSync(display, False);
    const Atom state = XInternAtom(display, "_NET_WM_STATE", False);
    const Atom above = XInternAtom(display, "_NET_WM_STATE_ABOVE", False);
    XEvent event{};
    bool asked = false;
    while (XCheckTypedEvent(display, ClientMessage, &event))
        asked = asked || (event.xclient.window == window && event.xclient.message_type == state &&
                          event.xclient.data.l[0] == 1 &&
                          static_cast<Atom>(event.xclient.data.l[1]) == above);
    return asked;
}

// Relative mouse mode holds the pointer, so nobody else can grab it.
bool pointer_is_grabbed(Display* display) {
    const int answer = XGrabPointer(display, DefaultRootWindow(display), False, 0, GrabModeAsync,
                                    GrabModeAsync, None, None, CurrentTime);
    if (answer == GrabSuccess)
        XUngrabPointer(display, CurrentTime);
    XSync(display, False);
    return answer == AlreadyGrabbed;
}

void send_close(Display* display, Window window) {
    XEvent event{};
    event.xclient.type = ClientMessage;
    event.xclient.window = window;
    event.xclient.message_type = XInternAtom(display, "WM_PROTOCOLS", False);
    event.xclient.format = 32;
    event.xclient.data.l[0] = static_cast<long>(XInternAtom(display, "WM_DELETE_WINDOW", False));
    event.xclient.data.l[1] = CurrentTime;
    XSendEvent(display, window, False, NoEventMask, &event);
    XFlush(display);
}

void click_at(Display* display, Window window, int x, int y) {
    int root_x = 0, root_y = 0;
    Window child = 0;
    XTranslateCoordinates(display, window, DefaultRootWindow(display), x, y, &root_x, &root_y,
                          &child);
    XTestFakeMotionEvent(display, DefaultScreen(display), root_x, root_y, CurrentTime);
    XTestFakeButtonEvent(display, 1, True, CurrentTime);
    XTestFakeButtonEvent(display, 1, False, CurrentTime);
    XSync(display, False);
}

FRAMEWORK_TEST(window_is_created_resized_and_receives_a_server_click) {
    Display* display = framework_test::open_x_display();
    CHECK(display != nullptr);
    if (!display)
        return;

    ClickProbe root;
    root.set_bounds({0, 0, 400, 300});

    view::SdlWindowHost::Options options;
    options.title = "vellum-linux-window-test";
    options.width = 400;
    options.height = 300;
    auto host = view::SdlWindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) {
        XCloseDisplay(display);
        return;
    }

    constexpr unsigned kRequestedWidth = 520;
    constexpr unsigned kRequestedHeight = 380;
    Window window = 0;
    Geometry initial, resized;
    int ups_before_click = -1;
    bool resize_seen = false;
    bool close_seen = false;
    bool visible_seen = false;
    bool topmost_seen = false;
    bool grabbed_before = true;
    bool relative_seen = false;
    float dpi = 0.0f;
    view::Size max_dimensions{};
    int ticks = 0;

    host->set_resize_callback([&](uint32_t, uint32_t) { resize_seen = true; });
    host->set_close_callback([&] { close_seen = true; });

    host->set_idle_callback([&] {
        ++ticks;
        if (ticks == 4) {
            window = reinterpret_cast<Window>(host->native_content_view_handle());
            if (window != 0) {
                initial = read_geometry(display, window);
                visible_seen = host->is_visible();
                dpi = host->dpi_scale();
                max_dimensions = host->max_dimensions();
                XSelectInput(display, DefaultRootWindow(display), SubstructureNotifyMask);
                XSync(display, False);
                if (!g_control)
                    host->set_always_on_top(true);
            }
        } else if (ticks == 5 && window != 0 && !g_control) {
            host->request_content_size(static_cast<float>(kRequestedWidth),
                                       static_cast<float>(kRequestedHeight));
        } else if (ticks == 14 && window != 0) {
            resized = read_geometry(display, window);
        } else if (ticks == 15 && window != 0) {
            ups_before_click = root.ups;
            if (!g_control) {
                click_at(display, window, 100, 100);
            }
        } else if (ticks == 16 && window != 0) {
            topmost_seen = asked_to_stay_above(display, window);
        } else if (ticks == 20 && window != 0) {
            grabbed_before = pointer_is_grabbed(display);
            if (!g_control)
                host->set_mouse_relative_mode(true);
        } else if (ticks == 24 && window != 0) {
            relative_seen = pointer_is_grabbed(display);
            host->set_mouse_relative_mode(false);
        } else if (ticks == 26 && window != 0) {
            send_close(display, window);
        } else if (ticks > 60) {
            // The window never reached a handle or the close never arrived.
            if (window != 0)
                send_close(display, window);
        }
    });

    std::thread watchdog([] {
        std::this_thread::sleep_for(std::chrono::seconds(40));
        std::fprintf(stderr, "FAIL window test watchdog: the event loop never returned\n");
        std::_Exit(3);
    });
    watchdog.detach();

    host->run_event_loop();

    CHECK(window != 0);
    CHECK(initial.ok);
    CHECK(initial.viewable);
    CHECK(initial.width == options.width);
    CHECK(initial.height == options.height);
    CHECK(host->content_width() == (g_control ? 400u : kRequestedWidth));
    CHECK(host->content_height() == (g_control ? 300u : kRequestedHeight));
    CHECK(visible_seen);
    CHECK(topmost_seen == !g_control);
    CHECK(!grabbed_before);
    CHECK(relative_seen == !g_control);
    CHECK(dpi > 0.0f);
    CHECK(max_dimensions.width > 0.0f);
    CHECK(max_dimensions.height > 0.0f);
    CHECK(resized.ok);
    CHECK(ups_before_click == 0);
    if (g_control) {
        // Nothing was requested and nothing was injected: no change may appear.
        CHECK(resized.width == initial.width);
        CHECK(resized.height == initial.height);
        CHECK(root.ups == 0);
    } else {
        CHECK(resize_seen);
        CHECK(resized.width == kRequestedWidth);
        CHECK(resized.height == kRequestedHeight);
        CHECK(root.ups == 1);
    }
    host.reset();
    CHECK(close_seen);
    CHECK(root.window_host() == nullptr);
    XCloseDisplay(display);
}

// The loop of one window also serves the other: each gets only its own clicks,
// and closing one leaves the other running.
FRAMEWORK_TEST(each_of_two_windows_gets_its_own_click_and_close) {
    if (g_control)
        return;
    Display* display = framework_test::open_x_display();
    CHECK(display != nullptr);
    if (!display)
        return;

    ClickProbe first_root, second_root;
    view::SdlWindowHost::Options options;
    options.width = 300;
    options.height = 200;
    auto first = view::SdlWindowHost::create(first_root, options);
    auto second = view::SdlWindowHost::create(second_root, options);
    CHECK(first != nullptr);
    CHECK(second != nullptr);
    if (!first || !second) {
        first.reset();
        second.reset();
        XCloseDisplay(display);
        return;
    }
    int first_closes = 0, second_closes = 0;
    first->set_close_callback([&] { ++first_closes; });
    second->set_close_callback([&] { ++second_closes; });
    const auto handle = [](view::SdlWindowHost& host) {
        return reinterpret_cast<Window>(host.native_content_view_handle());
    };

    int tick = 0, step = 0;
    first->set_idle_callback([&] {
        if (++tick % 8 != 0)
            return;
        const Window a = handle(*first);
        switch (step++) {
        case 0:
            // Without a window manager both open at the same place.
            XMoveWindow(display, a, 0, 0);
            XMoveWindow(display, handle(*second), 320, 0);
            XSync(display, False);
            break;
        case 1:
            click_at(display, handle(*second), 100, 100);
            break;
        case 2:
            CHECK(second_root.ups == 1);
            CHECK(first_root.ups == 0);
            click_at(display, a, 100, 100);
            break;
        case 3:
            CHECK(first_root.ups == 1);
            CHECK(second_root.ups == 1);
            send_close(display, handle(*second));
            break;
        case 4:
            CHECK(second_closes == 1);
            CHECK(first_closes == 0);
            second.reset();
            CHECK(second_root.window_host() == nullptr);
            click_at(display, a, 120, 100);
            break;
        case 5:
            CHECK(first_root.ups == 2);
            CHECK(read_geometry(display, a).viewable);
            break;
        default:
            first->request_close();
            break;
        }
    });
    first->run_event_loop();
    CHECK(step >= 7);
    CHECK(first_closes == 1);
    first.reset();
    second.reset();
    XCloseDisplay(display);
}

// A separate process sets the X11 scale before SDL opens its first window.
// Read back both the painted square and untouched background from the server.
FRAMEWORK_TEST(scaled_pixels_and_input_agree) {
    struct Root final : view::View {
        int downs = 0;
        view::Point at{};
        void on_mouse_down(view::Point p) override {
            ++downs;
            at = p;
        }
        void paint(vellum::canvas::Canvas& canvas) override {
            canvas.set_fill_color(vellum::canvas::Color::hex(0xE02010));
            canvas.fill_rect(40, 30, 20, 20);
        }
    } root;
    Display* display = framework_test::open_x_display();
    CHECK(display != nullptr);
    if (!display) return;
    view::SdlWindowHost::Options options;
    options.width = 240;
    options.height = 160;
    options.min_width = 180;
    options.min_height = 120;
    options.background_rgb = 0x204080;
    auto host = view::SdlWindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) {
        XCloseDisplay(display);
        return;
    }
    const Window window = reinterpret_cast<Window>(host->native_content_view_handle());
    int tick = 0;
    host->set_idle_callback([&] {
        ++tick;
        if (tick == 8) {
            CHECK(host->dpi_scale() == 2.0f);
            const auto size = read_geometry(display, window);
            CHECK(size.viewable && size.width == 480 && size.height == 320);
            CHECK(host->content_width() == 240 && host->content_height() == 160);
            CHECK(root.bounds().width == 240 && root.bounds().height == 160);
            if (size.viewable && size.width > 150 && size.height > 80) {
                XImage* image = XGetImage(display, window, 0, 0, 151, 81, AllPlanes, ZPixmap);
                CHECK(image != nullptr);
                if (image) {
                    CHECK((XGetPixel(image, 100, 80) & 0xffffff) == 0xE02010);
                    CHECK((XGetPixel(image, 150, 80) & 0xffffff) == 0x204080);
                    XDestroyImage(image);
                }
                click_at(display, window, 100, 80);
            }
        } else if (tick == 16) {
            CHECK(root.downs == 1);
            CHECK(root.at.x == 50 && root.at.y == 40);
            host->request_content_size(90, 60);
        } else if (tick == 24) {
            const auto size = read_geometry(display, window);
            CHECK(size.width == 360 && size.height == 240);
            CHECK(host->content_width() == 180 && host->content_height() == 120);
            host->request_close();
        }
    });
    host->run_event_loop();
    CHECK(tick >= 24);
    host.reset();
    XCloseDisplay(display);
}

} // namespace

int main(int argc, char** argv) {
    g_control = argc > 1 && std::strcmp(argv[1], "--control") == 0;
    if (const char* display = std::getenv("DISPLAY"); display == nullptr || *display == '\0') {
        std::printf("SKIP no X display (run under xvfb-run)\n");
        return 77;
    }
    Display* probe = framework_test::open_x_display();
    if (!probe) {
        std::printf("SKIP the X display cannot be opened\n");
        return 77;
    }
    int event_base = 0, error_base = 0, major = 0, minor = 0;
    const bool has_xtest = XTestQueryExtension(probe, &event_base, &error_base, &major, &minor);
    XCloseDisplay(probe);
    if (!has_xtest) {
        std::printf("SKIP the X server has no XTest extension\n");
        return 77;
    }
    const bool scaled = argc > 1 && std::strcmp(argv[1], "--scaled") == 0;
    const auto selected = [scaled](const std::string& name) {
        return (name == "scaled_pixels_and_input_agree") == scaled;
    };
    return framework_test::run_selected(selected);
}

#else

int main() {
    std::printf("SKIP the X11 window test is Linux only\n");
    return 77;
}

#endif
