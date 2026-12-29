#pragma once

// Text from an X11 keyboard: the input method and input context of one editor
// window. The input method composes dead keys and the Compose key, or passes
// them to the user's input method program.
//
// Xlib takes the compose table from the process locale when the input method
// opens. That locale is the DAW's, and a plug-in must not change it: it also
// decides how the DAW reads numbers. In a process that never set a locale, dead
// keys compose the letters of Latin-1 only; plain keys still type every letter.

#include <vellum/view/input_events.hpp>

#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>

#include <algorithm>
#include <string>

namespace vellum::view::detail {

/// The key as a shortcut or a command: the letter of the keyboard's first
/// layout, whatever the active one types.
inline KeyCode key_code_from(XKeyEvent event) {
    KeySym key = XLookupKeysym(&event, 0);
    // Num Lock decides between a keypad key's digit and its arrow.
    char text[8];
    if (IsKeypadKey(key)) XLookupString(&event, text, sizeof text, &key, nullptr);
    if (key >= XK_F1 && key <= XK_F12)
        return static_cast<KeyCode>(static_cast<int>(KeyCode::f1) + static_cast<int>(key - XK_F1));
    switch (key) {
        case XK_Up: case XK_KP_Up: return KeyCode::up;
        case XK_Down: case XK_KP_Down: return KeyCode::down;
        case XK_Left: case XK_KP_Left: return KeyCode::left;
        case XK_Right: case XK_KP_Right: return KeyCode::right;
        case XK_Home: case XK_KP_Home: return KeyCode::home;
        case XK_End: case XK_KP_End: return KeyCode::end_;
        case XK_Page_Up: case XK_KP_Page_Up: return KeyCode::page_up;
        case XK_Page_Down: case XK_KP_Page_Down: return KeyCode::page_down;
        case XK_BackSpace: return KeyCode::backspace;
        case XK_Delete: case XK_KP_Delete: return KeyCode::delete_;
        case XK_Tab: case XK_ISO_Left_Tab: return KeyCode::tab;
        case XK_Return: case XK_KP_Enter: return KeyCode::enter;
        case XK_Escape: return KeyCode::escape;
        default: return key >= 32 && key < 127 ? static_cast<KeyCode>(key) : KeyCode::unknown;
    }
}

class X11TextInput {
public:
    X11TextInput() = default;
    ~X11TextInput() { close(); }
    X11TextInput(const X11TextInput&) = delete;
    X11TextInput& operator=(const X11TextInput&) = delete;

    /// Starts or stops typing into `window`. The input method opens with the
    /// first text field, because most editors never need one.
    void set_active(Display* display, Window window, bool active) {
        if (active == active_) return;
        active_ = active;
        if (active) open(display, window);
        if (!context_) return;
        if (active) XSetICFocus(context_);
        else {
            reset();
            XUnsetICFocus(context_);
        }
    }

    bool active() const { return active_; }

    /// Drops a half-composed letter.
    void reset() {
        if (!context_) return;
        if (char* unfinished = Xutf8ResetIC(context_)) XFree(unfinished);
    }

    /// The events the input method asks the window to select. They can include
    /// key presses, which are the DAW's while nobody types here.
    long event_mask() const { return active_ ? event_mask_ : NoEventMask; }

    /// The UTF-8 text of a key press the input method let through.
    std::string text(XKeyEvent& event) {
        std::string text(32, '\0');
        if (context_) {
            Status status = 0;
            KeySym key = NoSymbol;
            int length = Xutf8LookupString(context_, &event, text.data(),
                                           static_cast<int>(text.size()), &key, &status);
            if (status == XBufferOverflow) {
                text.resize(static_cast<std::size_t>(length));
                length = Xutf8LookupString(context_, &event, text.data(), length, &key, &status);
            }
            const bool has_text = status == XLookupChars || status == XLookupBoth;
            text.resize(has_text ? static_cast<std::size_t>(length) : 0);
        } else {
            // No input method opened: Xlib gives Latin-1, and composes nothing.
            const int length = XLookupString(&event, text.data(), static_cast<int>(text.size()),
                                             nullptr, nullptr);
            std::string utf8;
            for (int i = 0; i < length; ++i) {
                const auto byte = static_cast<unsigned char>(text[static_cast<std::size_t>(i)]);
                if (byte < 0x80) utf8 += static_cast<char>(byte);
                else {
                    utf8 += static_cast<char>(0xC0 | (byte >> 6));
                    utf8 += static_cast<char>(0x80 | (byte & 0x3F));
                }
            }
            text = std::move(utf8);
        }
        // Backspace, Tab, Return, Escape and Delete are keys, not text.
        std::erase_if(text, [](unsigned char c) { return c < 0x20 || c == 0x7F; });
        return text;
    }

    /// Before the window or the connection goes away.
    void close() {
        if (context_) XDestroyIC(context_);
        if (method_) XCloseIM(method_);
        context_ = nullptr;
        method_ = nullptr;
        event_mask_ = 0;
        active_ = false;
    }

private:
    void open(Display* display, Window window) {
        if (context_) return;
        // Unset modifiers name no input method program, not even the user's.
        // Ones the DAW has set are kept.
        if (!XSetLocaleModifiers(nullptr)) XSetLocaleModifiers("");
        if (!method_) method_ = XOpenIM(display, nullptr, nullptr, nullptr);
        if (!method_) return;
        XIMCallback gone{reinterpret_cast<XPointer>(this), &X11TextInput::method_gone};
        XSetIMValues(method_, XNDestroyCallback, &gone, nullptr);
        context_ = XCreateIC(method_, XNInputStyle, XIMPreeditNothing | XIMStatusNothing,
                             XNClientWindow, window, XNFocusWindow, window, nullptr);
        if (context_) XGetICValues(context_, XNFilterEvents, &event_mask_, nullptr);
    }

    // The input method program ended. Xlib has freed both objects.
    static void method_gone(XIM, XPointer self, XPointer) {
        auto* input = reinterpret_cast<X11TextInput*>(self);
        input->method_ = nullptr;
        input->context_ = nullptr;
        input->event_mask_ = 0;
        input->active_ = false;  // the next sync opens it again
    }

    XIM method_ = nullptr;
    XIC context_ = nullptr;
    long event_mask_ = 0;
    bool active_ = false;
};

} // namespace vellum::view::detail
