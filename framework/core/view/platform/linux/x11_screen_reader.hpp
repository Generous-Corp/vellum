#pragma once

#include <vellum/platform/dbus.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/view.hpp>

#include <dlfcn.h>

#include <atomic>
#include <memory>
#include <system_error>
#include <thread>
#include <utility>

namespace vellum::view::detail {

/// Connects one editor to the desktop's screen readers, from its UI timer.
///
/// The desktop starts the accessibility bus and its registry when they are
/// first asked for, and may take seconds. A thread asks first, and the editor
/// connects once both have answered, so its own calls do not wait for that. A
/// registry that answers and then hangs can still hold up the call that
/// registers the editor, once, until that times out after five seconds.
class X11ScreenReader {
public:
    /// The desktop's part, on the thread. Returns whether there is a bus.
    static bool wake_desktop() {
        platform::DBus bus;
        if (!bus.connect_session() || !bus.connect_a11y_bus()) return false;
        // Without a registry the editor's own call says so, at once by then.
        bus.call_method("org.a11y.atspi.Registry", "/", "org.freedesktop.DBus.Peer", "Ping",
                        nullptr, nullptr);
        return true;
    }

    /// Answers the calls that wait. `report_place` tells the provider where the
    /// editor is. A value set by the screen reader runs view code, which may
    /// destroy this object: `still_open` is asked before it is used again.
    template <typename StillOpen, typename ReportPlace>
    void serve(View& root, StillOpen still_open, ReportPlace report_place) {
        if (!desktop_) ask_desktop();
        if (*desktop_ != Desktop::ready) return;
        // The provider may still be inside the call that closes the editor.
        AccessibilityRegistration provider = std::move(provider_);
        if (!provider.get())
            provider = AccessibilityRegistration(init_accessibility(root, nullptr));
        report_place(provider.get());
        accessibility_pump(provider.get());
        if (still_open()) provider_ = std::move(provider);
    }

    void close() { provider_.release(); }

private:
    enum class Desktop { asked, ready, absent };

    // Keeps the library this code is in loaded until the process ends, because
    // the thread below may still run when the application is done with it. An
    // application that has this code in its own program needs no pin.
    static void stay_loaded() {
        static const char here = 0;
        Dl_info library{};
        if (!dladdr(&here, &library) || !library.dli_fname) return;
        if (void* pinned = dlopen(library.dli_fname, RTLD_LAZY | RTLD_NOLOAD | RTLD_NODELETE))
            dlclose(pinned);  // the pin stays
    }

    // Not joined, so that closing the window never waits for the desktop.
    void ask_desktop() {
        stay_loaded();
        desktop_ = std::make_shared<std::atomic<Desktop>>(Desktop::asked);
        try {
            std::thread([state = desktop_] {
                *state = wake_desktop() ? Desktop::ready : Desktop::absent;
            }).detach();
        } catch (const std::system_error&) {
            *desktop_ = Desktop::absent;
        }
    }

    std::shared_ptr<std::atomic<Desktop>> desktop_;
    AccessibilityRegistration provider_;
};

}  // namespace vellum::view::detail
