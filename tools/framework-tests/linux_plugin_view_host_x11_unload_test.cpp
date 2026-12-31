// An application lets go of Vellum's library while the thread that connects the
// editor to the desktop's screen readers still waits. The library must then stay
// until that thread is done. This program links none of the library: it looks up
// the functions it calls, and the rest are virtual.
//
//   xvfb-run -a ctest -R linux-plugin-view-host-x11-unload

#include "framework_test.hpp"
#include "x11_accessibility_desktop.hpp"
#include "x11_display.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include <X11/Xlib.h>
#include <dlfcn.h>

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <new>
#include <string>
#include <thread>

namespace {
std::atomic<bool> refuse_pins{false};
std::atomic<int> refused_pins{0};
}  // namespace

// Vellum's library calls this one too, because the program comes first.
extern "C" __attribute__((visibility("default"))) void* dlopen(const char* name, int flags) noexcept {
    static const auto real = reinterpret_cast<void* (*)(const char*, int)>(dlsym(RTLD_NEXT, "dlopen"));
    if ((flags & RTLD_NODELETE) && refuse_pins) {
        ++refused_pins;
        return nullptr;
    }
    return real(name, flags);
}

namespace {

using framework_test::DBus;
using framework_test::Desktop;
using vellum::view::PluginViewHost;
using vellum::view::View;

bool library_loaded() {
    std::FILE* const maps = std::fopen("/proc/self/maps", "r");
    if (!maps) return false;
    const std::string library = std::getenv("VELLUM_UNLOAD_LIBRARY");
    char line[4096];
    bool found = false;
    while (std::fgets(line, sizeof line, maps)) found |= std::string(line).find(library) != std::string::npos;
    std::fclose(maps);
    return found;
}

// Opens an editor, ticks it until `until` or a second has passed, closes it and
// lets go of the library. On a thread of its own, whose thread-local objects are
// gone with it: they would hold the library too.
template <typename Until>
void use_and_unload(bool application, Until until) {
    std::thread([&] {
        void* const library = dlopen(std::getenv("VELLUM_UNLOAD_LIBRARY"), RTLD_NOW | RTLD_LOCAL);
        if (!library) std::printf("  %s\n", dlerror());
        CHECK(library != nullptr);
        if (!library) return;
        CHECK(library_loaded());
        // View::View() and PluginViewHost::create(View&, const Options&)
        const auto construct = reinterpret_cast<void (*)(void*)>(dlsym(library, "_ZN6vellum4view4ViewC1Ev"));
        const auto create = reinterpret_cast<std::unique_ptr<PluginViewHost> (*)(View&, const PluginViewHost::Options&)>(
            dlsym(library, "_ZN6vellum4view14PluginViewHost6createERNS0_4ViewERKNS1_7OptionsE"));
        CHECK(construct && create);
        if (!construct || !create) return;
        Display* const display = framework_test::open_x_display();
        const Window window =
            XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0, 200, 100, 0, 0, 0);
        XMapWindow(display, window);
        XSync(display, False);
        alignas(View) unsigned char storage[sizeof(View)];
        construct(storage);
        View* const root = std::launder(reinterpret_cast<View*>(storage));
        PluginViewHost::Options options;
        options.size = {200, 100};
        options.use_gpu = false;
        options.keyboard = application ? PluginViewHost::Options::Keyboard::owned
                                       : PluginViewHost::Options::Keyboard::shared_with_host;
        auto host = create(*root, options);
        CHECK(host != nullptr);
        if (host) host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(window)));
        for (int i = 0; host && i < 200 && !until(); ++i) {
            host->advance_frame(i * 0.016);
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }
        host.reset();
        root->~View();
        XDestroyWindow(display, window);
        XCloseDisplay(display);
        dlclose(library);
    }).join();
}

// First, because a pin stays: without a connection nothing holds the library.
FRAMEWORK_TEST(x11_a_library_that_made_no_connection_unloads) {
    Desktop desktop;
    CHECK(desktop.ready());
    use_and_unload(/*application=*/false, [] { return false; });
    CHECK(desktop.connections() == 0);
    CHECK(!library_loaded());
}

FRAMEWORK_TEST(x11_a_library_that_cannot_stay_makes_no_connection) {
    Desktop desktop;
    CHECK(desktop.ready());
    refuse_pins = true;
    use_and_unload(/*application=*/true, [] { return false; });
    refuse_pins = false;
    CHECK(refused_pins == 1);
    CHECK(desktop.connections() == 0);
    CHECK(!library_loaded());
}

FRAMEWORK_TEST(x11_a_library_stays_for_a_connection_that_is_being_made) {
    Desktop desktop({}, std::chrono::milliseconds(1500));
    CHECK(desktop.ready());
    // It has the bus's address, and the registry does not answer yet.
    use_and_unload(/*application=*/true, [&] { return desktop.connections() > 0; });
    CHECK(desktop.connections() == 1);
    CHECK(desktop.editor().empty());
    CHECK(library_loaded());
    // The registry answers, and the thread returns into the library's code.
    for (int i = 0; i < 1000 && desktop.editor().empty(); ++i)
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    CHECK(!desktop.editor().empty());
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
}

}  // namespace

int main(int argc, char** argv) {
    Display* const display = framework_test::open_x_display();
    if (!display) {
        std::printf("SKIP no X display (run under xvfb-run)\n");
        return 77;
    }
    XCloseDisplay(display);
    if (DBus probe; !DBus::library_available() || !probe.connect_session()) {
        std::printf("SKIP no session bus (run under dbus-run-session)\n");
        return 77;
    }
    return framework_test::run_all(argc, argv);
}
