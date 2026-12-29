// Opens the X display for a test. Xvfb resets when its last client leaves and
// refuses connections meanwhile, so a test that starts right after another one
// ended can be turned away by a running server. A set DISPLAY is therefore
// tried for up to two seconds, and a server that still does not answer fails the
// test. Without a DISPLAY there is no server to test on, and this returns null.
#pragma once

#include <X11/Xlib.h>
#include <unistd.h>

#include <cstdio>
#include <cstdlib>

namespace framework_test {

inline Display* open_x_display() {
    const char* name = std::getenv("DISPLAY");
    if (name == nullptr || *name == '\0')
        return nullptr;
    for (int attempt = 0; attempt < 40; ++attempt) {
        if (Display* display = XOpenDisplay(nullptr))
            return display;
        ::usleep(50'000);
    }
    std::printf("FAIL the X server %s does not answer\n", name);
    std::fflush(stdout);
    std::_Exit(1);
}

}  // namespace framework_test
