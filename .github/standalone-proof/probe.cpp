// Moves the real pointer over a window in steps and prints, for each picture the
// X server shows, where it was shown: CURSOR <picture> <name> <points> <box>.
#include <X11/Xlib.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/Xfixes.h>

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <map>
#include <string>
#include <unistd.h>

struct Seen { std::string name; int n = 0, x0 = 1 << 20, y0 = 1 << 20, x1 = 0, y1 = 0; };

int main(int argc, char** argv) {
    Display* d = XOpenDisplay(nullptr);
    int e = 0, err = 0, major = 4, minor = 0;
    if (argc != 2 || !d || !XFixesQueryExtension(d, &e, &err)) return 2;
    XFixesQueryVersion(d, &major, &minor);
    const Window w = std::strtoul(argv[1], nullptr, 0);
    XWindowAttributes a{};
    XGetWindowAttributes(d, w, &a);
    int left = 0, top = 0;
    Window child = 0;
    XTranslateCoordinates(d, w, DefaultRootWindow(d), 0, 0, &left, &top, &child);
    std::printf("WINDOW %dx%d at %d,%d\n", a.width, a.height, left, top);
    std::map<std::uint64_t, Seen> seen;
    for (int y = 10; y < a.height; y += 20)
        for (int x = 10; x < a.width; x += 20) {
            XTestFakeMotionEvent(d, -1, left + x, top + y, CurrentTime);
            XSync(d, False);
            usleep(120000);
            XFixesCursorImage* i = XFixesGetCursorImage(d);
            if (!i) return 2;
            std::uint64_t h = 1469598103934665603ull;
            const auto mix = [&h](std::uint64_t v) { h = (h ^ v) * 1099511628211ull; };
            mix(i->width); mix(i->height); mix(i->xhot); mix(i->yhot);
            for (int p = 0; p < i->width * i->height; ++p) mix(i->pixels[p] & 0xffffffff);
            Seen& s = seen[h];
            s.name = i->name && *i->name ? i->name : "-";
            ++s.n;
            s.x0 = std::min(s.x0, x); s.y0 = std::min(s.y0, y);
            s.x1 = std::max(s.x1, x); s.y1 = std::max(s.y1, y);
            XFree(i);
        }
    for (const auto& [h, s] : seen)
        std::printf("CURSOR %016llx %s %d %d,%d-%d,%d\n", static_cast<unsigned long long>(h),
                    s.name.c_str(), s.n, s.x0, s.y0, s.x1, s.y1);
    XCloseDisplay(d);
}
