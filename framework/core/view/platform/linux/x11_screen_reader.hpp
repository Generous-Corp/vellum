#pragma once

#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/view.hpp>

#include <dlfcn.h>
#include <link.h>

#include <atomic>
#include <memory>
#include <system_error>
#include <thread>
#include <utility>

namespace vellum::view::detail {

/// Connects one editor to the desktop's screen readers, from its UI timer.
///
/// The desktop starts the accessibility bus and its registry when they are
/// first asked for, may take seconds, and may hang. So a thread connects, and
/// the editor takes the connection over once it is made.
class X11ScreenReader {
public:
    /// Answers the calls that wait. `report_place` tells the provider where the
    /// editor is. A value set by the screen reader runs view code, which may
    /// destroy this object: `still_open` is asked before it is used again.
    template <typename StillOpen, typename ReportPlace>
    void serve(View& root, StillOpen still_open, ReportPlace report_place) {
        // The provider may still be inside the call that closes the editor, or
        // one that runs the UI's timers again. That call finds no provider here
        // and no connection left to take, and returns.
        AccessibilityRegistration provider = std::move(provider_);
        if (!provider.get()) {
            if (!desktop_) ask_desktop();
            if (!desktop_->answered || !desktop_->connection) return;
            provider = AccessibilityRegistration(
                init_accessibility_connected(root, std::move(desktop_->connection)));
        }
        report_place(provider.get());
        accessibility_pump(provider.get());
        if (still_open()) provider_ = std::move(provider);
    }

    /// Also drops a connection that is still being made or was not taken over.
    void close() {
        provider_.release();
        desktop_.reset();
    }

private:
    struct Desktop {
        std::shared_ptr<AccessibilityConnection> connection;  // none without a bus
        std::atomic<bool> answered{false};  // set last: the connection is the editor's then
    };

    // Keeps the library this code is in loaded until the process ends, because
    // the thread below may still run when the application is done with it.
    // Returns false when it could be unloaded all the same. An application that
    // has this code in its own program needs no pin.
    static bool stay_loaded() {
        static const char here = 0;
        Dl_info library{};
        void* map = nullptr;
        if (!dladdr1(&here, &library, &map, RTLD_DL_LINKMAP) || !map) return false;
        const char* const name = static_cast<const link_map*>(map)->l_name;
        if (!*name) return true;  // the program itself
        void* const pinned = dlopen(name, RTLD_LAZY | RTLD_NOLOAD | RTLD_NODELETE);
        if (!pinned) return false;
        dlclose(pinned);  // the pin stays
        return true;
    }

    // Not joined, so that closing the window never waits for the desktop.
    void ask_desktop() {
        desktop_ = std::make_shared<Desktop>();
        if (!stay_loaded()) {
            runtime::log_error("Linux editor: no screen reader support, because its library cannot be kept loaded");
            desktop_->answered = true;
            return;
        }
        try {
            std::thread([desktop = desktop_] {
                desktop->connection = connect_accessibility(10000);
                desktop->answered = true;
            }).detach();
        } catch (const std::system_error&) {
            desktop_->answered = true;
        }
    }

    std::shared_ptr<Desktop> desktop_;
    AccessibilityRegistration provider_;
};

}  // namespace vellum::view::detail
