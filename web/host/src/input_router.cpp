#include "input_router.hpp"

#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/ui_components.hpp>

#include <array>
#include <cmath>
#include <utility>
#include <vector>

namespace vellum::view::web {

uint16_t modifier_flags(bool shift, bool control, bool alt, bool meta, bool apple) {
    uint16_t flags = kModNone;
    if (shift)
        flags |= kModShift;
    if (control || (apple && meta))
        flags |= kModCtrl;
    if (alt)
        flags |= kModAlt;
    if (meta)
        flags |= static_cast<uint16_t>(kModMeta | kModCmd);
    return flags;
}

KeyCode key_code(std::string_view key) {
    if (key.size() == 1) {
        const char c = key[0];
        if (c >= 'A' && c <= 'Z')
            return static_cast<KeyCode>(c - 'A' + 'a');
        if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == ' ' || c == ';' || c == '\'')
            return static_cast<KeyCode>(c);
        return KeyCode::unknown;
    }
    static constexpr std::array<std::pair<std::string_view, KeyCode>, 25> named{{
        {"ArrowLeft", KeyCode::left}, {"ArrowRight", KeyCode::right},
        {"ArrowUp", KeyCode::up}, {"ArrowDown", KeyCode::down},
        {"Home", KeyCode::home}, {"End", KeyCode::end_},
        {"PageUp", KeyCode::page_up}, {"PageDown", KeyCode::page_down},
        {"Backspace", KeyCode::backspace}, {"Delete", KeyCode::delete_},
        {"Tab", KeyCode::tab}, {"Enter", KeyCode::enter}, {"Escape", KeyCode::escape},
        {"F1", KeyCode::f1}, {"F2", KeyCode::f2}, {"F3", KeyCode::f3}, {"F4", KeyCode::f4},
        {"F5", KeyCode::f5}, {"F6", KeyCode::f6}, {"F7", KeyCode::f7}, {"F8", KeyCode::f8},
        {"F9", KeyCode::f9}, {"F10", KeyCode::f10}, {"F11", KeyCode::f11}, {"F12", KeyCode::f12},
    }};
    for (const auto& [name, code] : named)
        if (name == key)
            return code;
    return KeyCode::unknown;
}

float wheel_pixels(float delta, int delta_mode, float page_height) {
    constexpr float line_height = 16.0f;
    if (delta_mode == 1)
        return delta * line_height;
    return delta_mode == 2 ? delta * page_height : delta;
}

namespace {

MouseEvent gesture_event(const PointerInput& input, MouseButton button, MousePhase phase) {
    MouseEvent event;
    event.position = input.position;
    event.window_position = input.position;
    event.button = button;
    event.modifiers = input.modifiers;
    event.phase = phase;
    event.is_down = phase != MousePhase::release;
    event.pointer_id = input.pointer.pointer_id;
    event.pointer_type = input.pointer.type;
    event.pressure = input.pointer.pressure;
    event.altitude_angle = input.pointer.altitude_angle;
    event.azimuth_angle = input.pointer.azimuth_angle;
    return event;
}

} // namespace

WebInputRouter::WebInputRouter(View& root, std::function<void()> request_repaint)
    : root_(root), request_repaint_(std::move(request_repaint)), mouse_(root) {}

WebInputRouter::~WebInputRouter() {
    alive_->store(false);
    for (const auto& [id, contact] : contacts_)
        end_pointer_press(root_, contact.button, contact.pointer);
}

bool WebInputRouter::gone(const std::shared_ptr<std::atomic<bool>>& alive) const {
    return !alive->load();
}

void WebInputRouter::finish(const std::shared_ptr<std::atomic<bool>>& alive) {
    if (alive->load() && request_repaint_)
        request_repaint_();
}

int WebInputRouter::count_clicks(const PointerInput& input) {
    // A pointer event carries no click count: PointerEvent.detail is always 0.
    constexpr double window_ms = 500;
    constexpr float radius = 6.0f;
    const bool continues = input.button == last_button_ && input.pointer.type == last_type_ &&
                           input.time_ms - last_press_ms_ <= window_ms &&
                           std::abs(input.position.x - last_press_.x) <= radius &&
                           std::abs(input.position.y - last_press_.y) <= radius;
    clicks_ = continues ? clicks_ + 1 : 1;
    last_press_ms_ = input.time_ms;
    last_press_ = input.position;
    last_button_ = input.button;
    last_type_ = input.pointer.type;
    return clicks_;
}

void WebInputRouter::pointer_down(const PointerInput& input) {
    const auto alive = alive_;
    const int clicks = count_clicks(input);
    if (input.pointer.type == PointerType::mouse)
        mouse_.press(input.position, input.button, input.modifiers, clicks);
    else
        contact_down(input, clicks);
    finish(alive);
}

void WebInputRouter::contact_down(const PointerInput& input, int clicks) {
    const auto alive = alive_;
    const int id = input.pointer.pointer_id;
    // A press whose release never came.
    if (contacts_.contains(id)) {
        cancel_contact(id, input.modifiers);
        if (gone(alive))
            return;
    }
    contacts_[id] = {{}, input.position, input.button, clicks, input.pointer};
    note_pointer_press(root_, input.position, input.modifiers, input.button, input.pointer);

    // Callbacks may end this press or start another with the same id, and
    // either may move the map's entries: look the contact up after each.
    const auto view = [&]() -> View* {
        const auto it = contacts_.find(id);
        return it == contacts_.end() ? nullptr : it->second.view.live_in(root_);
    };
    View* target = nullptr;
    bool overlay_owns = false;
    if (auto* combo = enabled_open_popup_in(root_)) {
        float x = 0, y = 0, w = 0, h = 0;
        if (combo->dropdown_window_rect(x, y, w, h) && Rect{x, y, w, h}.contains(input.position)) {
            target = combo;
            overlay_owns = true;
        }
    }
    if (!target) {
        const auto overlay = route_press_to_active_overlay(root_, input.position);
        if (gone(alive) || overlay.consume_press || !contacts_.contains(id))
            return;
        overlay_owns = overlay.routing == OverlayPressRouting::routed;
        target = overlay_owns ? overlay.target : root_.hit_test(input.position);
        if (gone(alive) || !contacts_.contains(id))
            return;
        contacts_[id].view.set(target);
        ComboBox::notify_global_click(target);
        if (gone(alive) || !view())
            return;
        transfer_input_focus(root_, view(), FocusCause::pointer);
        if (gone(alive) || !view())
            return;
    } else {
        contacts_[id].view.set(target);
    }
    if (!overlay_owns &&
        should_yield_to_gesture(root_, gesture_event(input, input.button, MousePhase::press))) {
        if (!gone(alive) && contacts_.contains(id))
            contacts_[id].view.reset();
        return;
    }
    if (gone(alive) || !view())
        return;
    deliver_mouse_down(root_, view(), input.position, input.modifiers, clicks, true, input.button,
                       MouseDownHost{}, input.pointer);
}

void WebInputRouter::pointer_move(const PointerInput& input) {
    const auto alive = alive_;
    if (input.pointer.type == PointerType::mouse) {
        // A second button is reported as a move: only the first press and the
        // last release have events of their own.
        if (input.button != MouseButton::none) {
            if (input.held & HostPointerSession::button_bit(input.button))
                mouse_.press(input.position, input.button, input.modifiers, 1);
            else
                mouse_.release(input.position, input.button, input.modifiers);
        }
        if (gone(alive))
            return;
        mouse_.motion(input.position, input.modifiers, input.held);
        finish(alive);
        return;
    }

    const auto it = contacts_.find(input.pointer.pointer_id);
    if (it == contacts_.end()) {
        if (input.pointer.type == PointerType::pen)
            deliver_hover_move(root_, input.position, input.modifiers, input.pointer);
        finish(alive);
        return;
    }
    it->second.position = input.position;
    const MouseButton button = it->second.button;
    const int clicks = it->second.clicks;
    ViewCapture capture = it->second.view;
    // Taken from the contact first: a handoff runs callbacks that may press again.
    View* target = capture.live_in(root_);
    const bool claimed = yield_to_gesture_with_handoff(
        root_, target, gesture_event(input, button, MousePhase::drag), clicks);
    if (gone(alive))
        return;
    if (claimed) {
        const auto now = contacts_.find(input.pointer.pointer_id);
        if (now != contacts_.end())
            now->second.view.reset();
    } else {
        deliver_mouse_drag(root_, capture.live_in(root_), input.position, input.modifiers, clicks,
                           button, input.pointer);
    }
    finish(alive);
}

void WebInputRouter::pointer_up(const PointerInput& input) {
    const auto alive = alive_;
    if (input.pointer.type == PointerType::mouse) {
        mouse_.release(input.position, input.button, input.modifiers);
        finish(alive);
        return;
    }
    auto node = contacts_.extract(input.pointer.pointer_id);
    if (node.empty())
        return;
    const Contact contact = node.mapped();
    end_pointer_press(root_, contact.button, input.pointer);
    const bool claimed =
        contact.button == MouseButton::left &&
        should_yield_to_gesture(root_, gesture_event(input, contact.button, MousePhase::release));
    if (gone(alive))
        return;
    if (!claimed) {
        MouseUpHost host;
        host.fire_click = [](const std::function<void()>& click, const std::string&, uint16_t) {
            if (click)
                click();
        };
        deliver_mouse_up(root_, contact.view.live_in(root_), input.position, input.modifiers,
                         contact.clicks, host, contact.button, input.pointer);
    }
    finish(alive);
}

void WebInputRouter::cancel_contact(int id, uint16_t modifiers) {
    auto node = contacts_.extract(id);
    if (node.empty())
        return;
    const auto alive = alive_;
    const Contact contact = node.mapped();
    end_pointer_press(root_, contact.button, contact.pointer);
    PointerInput input;
    input.position = contact.position;
    input.pointer = contact.pointer;
    input.modifiers = modifiers;
    MouseEvent event = gesture_event(input, contact.button, MousePhase::release);
    event.is_cancelled = true;
    root_.dispatch_gesture_pointer_event(event);
    if (gone(alive))
        return;
    deliver_mouse_cancel(root_, contact.view.live_in(root_), contact.position, modifiers,
                         contact.clicks, contact.button, contact.pointer);
}

void WebInputRouter::pointer_cancel(const PointerInput& input) {
    const auto alive = alive_;
    if (input.pointer.type == PointerType::mouse)
        mouse_.cancel(input.modifiers, /*buttons_lost=*/true);
    else
        cancel_contact(input.pointer.pointer_id, input.modifiers);
    finish(alive);
}

void WebInputRouter::pointer_leave() {
    if (mouse_.any_held() || !contacts_.empty())
        return;
    const auto alive = alive_;
    root_.simulate_hover({-1, -1});
    finish(alive);
}

void WebInputRouter::wheel(Point position, float dx, float dy, uint16_t modifiers) {
    const auto alive = alive_;
    deliver_mouse_wheel(root_, position, dx, dy, modifiers, WheelHost{});
    finish(alive);
}

PluginKeyDisposition WebInputRouter::key(std::string_view name, bool is_down, bool is_repeat,
                                         uint16_t modifiers) {
    const auto alive = alive_;
    if (!is_repeat && (name == "Shift" || name == "Control" || name == "Alt" || name == "Meta")) {
        deliver_modifier_keys_changed(root_, modifiers);
        if (gone(alive))
            return PluginKeyDisposition::forward_to_host;
    }
    PluginKeyOffer offer;
    offer.key = {key_code(name), modifiers, is_down, is_repeat};
    // A name such as "Enter" or "Shift" is several ASCII characters. A typed
    // character is one, or a sequence that starts outside ASCII.
    offer.is_function_key = name.size() > 1 && static_cast<unsigned char>(name[0]) < 0x80;
    offer.offer_global_hook = true;
    const auto disposition = route_plugin_key(root_, offer);
    finish(alive);
    return disposition;
}

bool WebInputRouter::text(const std::string& text) {
    View* focused = focused_input_under_root(root_);
    if (text.empty() || !focused || !focused->accepts_text_input())
        return false;
    const auto alive = alive_;
    const bool delivered = deliver_text_input(*focused, {text});
    finish(alive);
    return delivered;
}

void WebInputRouter::blur() {
    const auto alive = alive_;
    if (mouse_.any_held()) {
        mouse_.cancel(kModNone, /*buttons_lost=*/true);
        if (gone(alive))
            return;
    }
    std::vector<int> ids;
    for (const auto& [id, contact] : contacts_)
        ids.push_back(id);
    for (const int id : ids) {
        cancel_contact(id, kModNone);
        if (gone(alive))
            return;
    }
    // Keys released elsewhere are never reported here.
    deliver_modifier_keys_changed(root_, kModNone);
    finish(alive);
}

} // namespace vellum::view::web
