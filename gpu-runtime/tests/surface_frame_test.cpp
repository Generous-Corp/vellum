#include "../src/detail/dawn_surface_recovery.hpp"
#include <cstdio>

int main() {
    int failures = 0;
    const auto check = [&](bool ok, const char* message) {
        if (!ok) { std::fprintf(stderr, "%s\n", message); ++failures; }
    };
    {
        struct Drawable {
            bool acquired = true;
            unsigned presents = 0;
            void end_frame() { if (acquired) { ++presents; acquired = false; } }
            void discard_frame() { acquired = false; }
        } surface;
        check(!gpu_runtime::detail::present_dawn_surface_frame(surface, false), "a rejected drawable succeeded");
        check(!surface.acquired, "a rejected drawable stayed acquired");
        surface.end_frame();
        check(surface.presents == 0, "a later end_frame presented the rejected drawable");
        surface.acquired = true;
        check(gpu_runtime::detail::present_dawn_surface_frame(surface, true) && surface.presents == 1,
              "an accepted drawable was not presented");
    }

    return failures ? 1 : 0;
}
