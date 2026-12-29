#pragma once

// Browser input, described without a browser, routed into a View tree.
//
// input_web.cpp fills these events in from DOM events. Everything here is plain
// C++, so tests drive it directly. Routing policy is the framework's own: a
// mouse goes through HostPointerSession, a key through route_plugin_key, as in
// the SDL host. Touch and pen need more than one press at a time, which the
// session does not do, so they are routed here with the same delivery verbs.

#include <vellum/view/input_events.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/view.hpp>

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <string_view>
#include <unordered_map>

namespace vellum::view::web {

/// Held keys as `Modifier` flags. On an Apple device Command also counts as
/// Control: a WebAssembly build is not compiled for Apple, so the framework
/// takes Control as the main modifier and Command-C would otherwise do nothing.
uint16_t modifier_flags(bool shift, bool control, bool alt, bool meta, bool apple);

/// KeyboardEvent.key as a KeyCode, or `unknown`.
KeyCode key_code(std::string_view key);

/// WheelEvent deltas in CSS pixels, for a DOM deltaMode of 0 (pixels), 1
/// (lines) or 2 (pages of `page_height`).
float wheel_pixels(float delta, int delta_mode, float page_height);

struct PointerInput {
    Point position;              ///< In root coordinates.
    PointerAttributes pointer;   ///< pointer_id is 0 for the primary pointer.
    MouseButton button = MouseButton::none; ///< The button that changed, if one did.
    std::uint8_t held = 0;       ///< PointerEvent.buttons, which has button_bit's layout.
    uint16_t modifiers = 0;
    double time_ms = 0;
};

class WebInputRouter {
public:
    /// `request_repaint` runs after any input that may change what is painted.
    WebInputRouter(View& root, std::function<void()> request_repaint);
    ~WebInputRouter();
    WebInputRouter(const WebInputRouter&) = delete;
    WebInputRouter& operator=(const WebInputRouter&) = delete;

    // A handler may destroy the host, and this router with it. Every method
    // then returns without touching the router again.

    void pointer_down(const PointerInput& input);
    void pointer_move(const PointerInput& page_input);
    void pointer_up(const PointerInput& page_input);
    void pointer_cancel(const PointerInput& page_input);
    /// The pointer left the canvas with nothing pressed.
    void pointer_leave();
    void wheel(Point position, float dx, float dy, uint16_t modifiers);

    /// `insert_as_text` means the browser should turn the key into text, which
    /// then arrives through `text`.
    PluginKeyDisposition key(std::string_view name, bool is_down, bool is_repeat,
                             uint16_t modifiers);
    /// Typed, pasted or composed text. False when nothing takes text.
    bool text(const std::string& text);

    // An input method composing text, as the page's composition events report.
    void compose_begin();
    void compose(const std::string& marked);
    /// `text` is what to keep, or empty when the composition was dropped.
    void compose_end(const std::string& text);

    struct TextTarget {
        View* view = nullptr;           ///< Takes text now, or null.
        bool composition_ended = false; ///< The input method must be stopped.
    };
    /// Where text goes. A composition whose view lost focus is ended here, and
    /// what it had written stays. An end is reported once, also when an event
    /// noticed it before this call.
    TextTarget text_target();

    /// The page took the keyboard or the window: no release may ever arrive.
    void blur();

private:
    struct Contact {
        ViewCapture view;
        Point position;
        MouseButton button = MouseButton::left;
        int clicks = 1;
        PointerAttributes pointer;
        int source = 0; ///< The id the page gave it.
    };

    /// `input` under the id its contact has or would get. The browser has a
    /// primary touch and a primary pen, and both can be down at once.
    PointerInput with_own_id(PointerInput input) const;
    void contact_down(const PointerInput& page_input, int clicks);
    void cancel_contact(int id, uint16_t modifiers);
    int count_clicks(const PointerInput& input);
    /// The focused view if it takes text. Ends a composition in any other.
    View* current_text_view();

    /// Outlives the router, so that a method can tell it was destroyed.
    struct Life {
        std::function<void()> request_repaint;
        bool alive = true;
    };
    static bool gone(const std::shared_ptr<Life>& life);
    /// Asks for a repaint unless the router is gone.
    static void finish(const std::shared_ptr<Life>& life);

    View& root_;
    HostPointerSession mouse_;
    std::unordered_map<int, Contact> contacts_;
    std::shared_ptr<Life> life_;

    // The last press, which decides whether the next one is a double click.
    double last_press_ms_ = -1e9;
    Point last_press_{};
    MouseButton last_button_ = MouseButton::none;
    PointerType last_type_ = PointerType::mouse;
    int clicks_ = 0;

    bool composing_ = false;
    bool composition_ended_ = false; ///< Not reported by text_target yet.
    ViewCapture composing_view_;
};

} // namespace vellum::view::web
