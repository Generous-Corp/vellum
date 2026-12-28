#pragma once

#include <vellum/view/view.hpp>

#include <X11/Xlib.h>
#include <X11/cursorfont.h>

namespace vellum::view::detail {

/// The X cursor font's nearest shape. Xlib draws it from the user's cursor
/// theme when there is one. Styles the font has no picture for keep the arrow.
constexpr unsigned x11_cursor_shape(View::CursorStyle style) noexcept {
    using Style = View::CursorStyle;
    switch (style) {
        case Style::pointer: return XC_hand2;
        case Style::crosshair: return XC_crosshair;
        case Style::text: return XC_xterm;
        case Style::grab:
        case Style::grabbing:
        case Style::multi_directional_resize: return XC_fleur;
        case Style::not_allowed: return XC_X_cursor;
        case Style::horizontal_resize: return XC_sb_h_double_arrow;
        case Style::vertical_resize: return XC_sb_v_double_arrow;
        case Style::top_left_resize:
        case Style::bottom_right_resize: return XC_bottom_right_corner;
        case Style::top_right_resize:
        case Style::bottom_left_resize: return XC_bottom_left_corner;
        default: return XC_left_ptr;
    }
}

/// The cursor over one window. The X server frees it with the connection, so
/// there is nothing to do when the window or its host goes away.
class X11Cursor {
public:
    void show(Display* display, Window window, View::CursorStyle style) {
        const Cursor next = style == View::CursorStyle::invisible
                                ? invisible(display, window)
                                : XCreateFontCursor(display, x11_cursor_shape(style));
        if (next == None) return;
        XDefineCursor(display, window, next);
        replace(display, next);
    }

    /// Leaves the choice to the window around it.
    void clear(Display* display, Window window) {
        if (cursor_ == None) return;
        XUndefineCursor(display, window);
        replace(display, None);
    }

private:
    static Cursor invisible(Display* display, Window window) {
        const char empty[] = {0};
        const Pixmap bitmap = XCreateBitmapFromData(display, window, empty, 1, 1);
        if (bitmap == None) return None;
        XColor color{};
        const Cursor cursor = XCreatePixmapCursor(display, bitmap, bitmap, &color, &color, 0, 0);
        XFreePixmap(display, bitmap);
        return cursor;
    }

    void replace(Display* display, Cursor next) {
        if (cursor_ != None) XFreeCursor(display, cursor_);
        cursor_ = next;
        XFlush(display);
    }

    Cursor cursor_ = None;
};

}  // namespace vellum::view::detail
