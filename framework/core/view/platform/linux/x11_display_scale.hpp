#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <locale>
#include <sstream>
#include <string>
#include <string_view>

namespace vellum::view::detail {

// X11 window dimensions are unsigned 16-bit protocol values. Bound sizes
// before conversion so neither a protocol field nor a floating cast wraps.
inline bool valid_x11_scale(float scale) {
    return std::isfinite(scale) && scale >= 1.0f / 65535.0f && scale <= 65535.0f;
}
inline std::uint32_t x11_logical_size(std::uint32_t size, float scale) {
    return std::clamp(size, 1u, static_cast<std::uint32_t>(65535.0 / scale));
}

inline float xft_dpi_scale(std::string_view value) {
    const auto whitespace = [](char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; };
    while (!value.empty() && whitespace(value.front())) value.remove_prefix(1);
    while (!value.empty() && (whitespace(value.back()) || value.back() == '\0')) value.remove_suffix(1);
    // Xft uses a decimal point even when the host uses a decimal comma.
    // Keep decimal exponents, but reject leading signs and hexadecimal floats.
    if (value.empty() || value.front() == '+' || value.front() == '-' ||
        value.find_first_not_of("0123456789.eE+-") != std::string_view::npos) return 1.0f;
    std::istringstream input{std::string(value)};
    input.imbue(std::locale::classic());
    float dpi = 0;
    if (!(input >> dpi) || !input.eof()) return 1.0f;
    const float scale = dpi / 96.0f;
    return std::isfinite(scale) && scale >= 0.25f && scale <= 8.0f ? scale : 1.0f;
}

}  // namespace vellum::view::detail

#if defined(__linux__)
#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xresource.h>

namespace vellum::view::detail {

// Used only on the editor's UI thread and its own Display, under IgnoreXErrors.
// XResourceManagerString caches the initial property, so each read asks X again.
class X11DisplayScale {
public:
    void open(Display* display) {
        root_ = DefaultRootWindow(display);
        property_ = XInternAtom(display, "RESOURCE_MANAGER", False);
        XWindowAttributes attributes{};
        if (XGetWindowAttributes(display, root_, &attributes)) {
            previous_mask_ = attributes.your_event_mask;
            XSelectInput(display, root_, previous_mask_ | PropertyChangeMask);
            selected_ = true;
        }
    }
    void close(Display* display) {
        if (selected_) XSelectInput(display, root_, previous_mask_);
        selected_ = false;
    }
    long events_for(Window window, long events) const {
        return selected_ && window == root_ ? events | previous_mask_ | PropertyChangeMask : events;
    }
    bool changed(const XEvent& event) const {
        return event.type == PropertyNotify && event.xproperty.window == root_ &&
               event.xproperty.atom == property_;
    }
    float read(Display* display) const {
        Atom type = None;
        int format = 0;
        unsigned long count = 0, remaining = 0;
        unsigned char* bytes = nullptr;
        const int result = XGetWindowProperty(display, root_, property_, 0, 16384, False,
                                              XA_STRING, &type, &format, &count, &remaining, &bytes);
        float scale = 1.0f;
        if (result == Success && type == XA_STRING && format == 8 && remaining == 0 && bytes &&
            std::string_view(reinterpret_cast<char*>(bytes), count).find('\0') == std::string_view::npos) {
            XrmInitialize();
            XrmDatabase database = XrmGetStringDatabase(reinterpret_cast<char*>(bytes));
            if (database) {
                char* resource_type = nullptr;
                XrmValue value{};
                if (XrmGetResource(database, "Xft.dpi", "Xft.Dpi", &resource_type, &value) && value.addr)
                    scale = xft_dpi_scale({value.addr, value.size});
                XrmDestroyDatabase(database);
            }
        }
        if (bytes) XFree(bytes);
        return scale;
    }

private:
    Window root_ = None;
    Atom property_ = None;
    long previous_mask_ = 0;
    bool selected_ = false;
};

}  // namespace vellum::view::detail
#endif
