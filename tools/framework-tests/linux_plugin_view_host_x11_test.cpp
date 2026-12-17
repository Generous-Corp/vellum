#include "framework_test.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include <X11/Xlib.h>
#include <unistd.h>

#include <utility>
#include <vector>

#include <cstdint>

namespace {

using vellum::view::PluginViewHost;

FRAMEWORK_TEST(x11_child_attaches_resizes_and_maps) {
    Display* display = XOpenDisplay(nullptr);
    if (!display) {
        framework_test::skip_case("no X display (run under xvfb-run)");
        return;
    }

    const Window parent = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0,
                                              640, 480, 0, 0, 0);
    XMapWindow(display, parent);
    XSync(display, False);

    vellum::view::View root;
    root.set_bounds({0, 0, 400, 300});
    PluginViewHost::Options options;
    options.size = {320, 240};
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) {
        XDestroyWindow(display, parent);
        XCloseDisplay(display);
        return;
    }

    host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(parent)));
    CHECK(host->is_attached());
    CHECK(host->native_handle() != nullptr);
    host->set_size(500, 280);
    CHECK(host->get_size().width == 500);
    CHECK(host->get_size().height == 280);

    host->set_design_viewport(400, 300);
    float sx = 0, sy = 0, tx = 0, ty = 0;
    CHECK(host->design_viewport_transform(sx, sy, tx, ty));
    CHECK(sx > 0 && sy > 0);
    host->pump_x_events();
    host->detach();
    CHECK(!host->is_attached());

    host.reset();
    XDestroyWindow(display, parent);
    XCloseDisplay(display);
}

// set_size() only flushes, so the ConfigureNotify for the first of two quick
// resizes is still queued when the second is issued. Taken at face value it
// reports the earlier size to the plug-in after the later one was requested.
FRAMEWORK_TEST(x11_stale_resize_echo_is_not_reported) {
    Display* display = XOpenDisplay(nullptr);
    if (!display) {
        framework_test::skip_case("no X display (run under xvfb-run)");
        return;
    }

    const Window parent = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0,
                                              640, 480, 0, 0, 0);
    XMapWindow(display, parent);
    XSync(display, False);

    vellum::view::View root;
    root.set_bounds({0, 0, 400, 300});
    PluginViewHost::Options options;
    options.size = {320, 240};
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) {
        XDestroyWindow(display, parent);
        XCloseDisplay(display);
        return;
    }

    host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(parent)));
    host->pump_x_events();
    std::vector<std::pair<uint32_t, uint32_t>> reported;
    host->set_resize_callback(
        [&reported](uint32_t w, uint32_t h) { reported.emplace_back(w, h); });

    host->set_size(360, 250);
    host->set_size(500, 280);
    // The host runs on its own connection; wait until the server has applied
    // both resizes so both ConfigureNotify events are queued for the pump.
    XSync(display, False);
    for (int i = 0; i < 50; ++i) {
        host->pump_x_events();
        usleep(10000);
    }

    CHECK(host->get_size().width == 500);
    CHECK(host->get_size().height == 280);
    for (const auto& [w, h] : reported) CHECK(w != 360u);

    // Positive control: the pump does report a resize that came from the host
    // (it is newer than the editor's own requests), so the empty list above
    // is the filter's doing and not a pump that never reports anything.
    XResizeWindow(display, static_cast<Window>(reinterpret_cast<uintptr_t>(host->native_handle())),
                  410, 290);
    XSync(display, False);
    for (int i = 0; i < 50 && reported.empty(); ++i) {
        host->pump_x_events();
        usleep(10000);
    }
    CHECK(!reported.empty());
    if (!reported.empty()) CHECK(reported.back() == std::make_pair(410u, 290u));

    host.reset();
    XDestroyWindow(display, parent);
    XCloseDisplay(display);
}

}  // namespace

int main() {
    return framework_test::run_all();
}
