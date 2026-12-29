#include "input_router.hpp"

#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>

#include <array>
#include <cmath>
#include <limits>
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
    : root_(root), mouse_(root), life_(std::make_shared<Life>(std::move(request_repaint))) {}

WebInputRouter::~WebInputRouter() {
    life_->alive = false;
    for (const auto& [id, contact] : contacts_)
        end_pointer_press(root_, contact.button, contact.pointer);
}

bool WebInputRouter::gone(const std::shared_ptr<Life>& life) { return !life->alive; }

void WebInputRouter::finish(const std::shared_ptr<Life>& life) {
    if (life->alive && life->request_repaint)
        life->request_repaint();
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
    // A button the framework has no name for, such as a pen's eraser.
    if (input.button == MouseButton::none)
        return;
    const auto life = life_;
    const int clicks = count_clicks(input);
    if (input.pointer.type == PointerType::mouse)
        mouse_.press(input.position, input.button, input.modifiers, clicks);
    else
        contact_down(input, clicks);
    finish(life);
}

PointerInput WebInputRouter::with_own_id(PointerInput input) const {
    if (input.pointer.type == PointerType::mouse)
        return input;
    const int source = input.pointer.pointer_id;
    for (const auto& [id, contact] : contacts_) {
        if (contact.pointer.type == input.pointer.type && contact.source == source) {
            input.pointer.pointer_id = id;
            return input;
        }
    }
    // Only the primary id is ever used twice, by one touch and one pen.
    if (contacts_.contains(source))
        input.pointer.pointer_id = std::numeric_limits<int>::max();
    return input;
}

void WebInputRouter::contact_down(const PointerInput& page_input, int clicks) {
    const PointerInput input = with_own_id(page_input);
    const auto life = life_;
    const int id = input.pointer.pointer_id;
    // A press whose release never came.
    if (contacts_.contains(id)) {
        cancel_contact(id, input.modifiers);
        if (gone(life))
            return;
    }
    contacts_[id] = {{}, input.position, input.button, clicks, input.pointer,
                     page_input.pointer.pointer_id};
    note_pointer_press(root_, input.position, input.modifiers, input.button, input.pointer);

    // Callbacks may end this press or start another with the same id, and
    // either may move the map's entries: look the contact up after each.
    const auto view = [&]() -> View* {
        const auto it = contacts_.find(id);
        return it == contacts_.end() ? nullptr : it->second.view.live_in(root_);
    };
    View* target = nullptr;
    bool overlay_owns = false;
    bool in_popup = false;
    if (auto* combo = enabled_open_popup_in(root_)) {
        float x = 0, y = 0, w = 0, h = 0;
        if (combo->dropdown_window_rect(x, y, w, h) && Rect{x, y, w, h}.contains(input.position)) {
            target = combo;
            overlay_owns = in_popup = true;
        }
    }
    if (!target) {
        const auto overlay = route_press_to_active_overlay(root_, input.position);
        if (gone(life) || overlay.consume_press || !contacts_.contains(id))
            return;
        overlay_owns = overlay.routing == OverlayPressRouting::routed;
        target = overlay_owns ? overlay.target : root_.hit_test(input.position);
        if (gone(life) || !contacts_.contains(id))
            return;
        contacts_[id].view.set(target);
        ComboBox::notify_global_click(target);
        if (gone(life) || !view())
            return;
        const bool focused = transfer_input_focus(root_, view(), FocusCause::pointer);
        if (gone(life) || !view())
            return;
        if (!focused) {
            contacts_[id].view.reset();
            return;
        }
    } else {
        contacts_[id].view.set(target);
    }
    // Recognizers hear the left button only, here and until the contact ends.
    if (!overlay_owns && input.button == MouseButton::left &&
        should_yield_to_gesture(root_, gesture_event(input, input.button, MousePhase::press))) {
        if (!gone(life) && contacts_.contains(id))
            contacts_[id].view.reset();
        return;
    }
    if (gone(life) || !view())
        return;
    if (input.button == MouseButton::right && !in_popup) {
        const bool menu = dispatch_context_menu(root_, view(), input.position);
        if (gone(life) || !view())
            return;
        if (menu) {
            contacts_[id].view.reset();
            return;
        }
    }
    deliver_mouse_down(root_, view(), input.position, input.modifiers, clicks, true, input.button,
                       MouseDownHost{}, input.pointer);
}

void WebInputRouter::pointer_move(const PointerInput& page_input) {
    const PointerInput input = with_own_id(page_input);
    const auto life = life_;
    if (input.pointer.type == PointerType::mouse) {
        // A second button is reported as a move: only the first press and the
        // last release have events of their own.
        if (input.button != MouseButton::none) {
            if (input.held & HostPointerSession::button_bit(input.button))
                mouse_.press(input.position, input.button, input.modifiers, 1);
            else
                mouse_.release(input.position, input.button, input.modifiers);
        }
        if (gone(life))
            return;
        mouse_.motion(input.position, input.modifiers, input.held);
        finish(life);
        return;
    }

    const auto it = contacts_.find(input.pointer.pointer_id);
    if (it == contacts_.end()) {
        if (input.pointer.type == PointerType::pen)
            deliver_hover_move(root_, input.position, input.modifiers, input.pointer);
        finish(life);
        return;
    }
    it->second.position = input.position;
    const MouseButton button = it->second.button;
    const int clicks = it->second.clicks;
    ViewCapture capture = it->second.view;
    // Taken from the contact first: a handoff runs callbacks that may press again.
    View* target = capture.live_in(root_);
    const bool claimed =
        button == MouseButton::left &&
        yield_to_gesture_with_handoff(root_, target, gesture_event(input, button, MousePhase::drag),
                                      clicks);
    if (gone(life))
        return;
    if (claimed) {
        const auto now = contacts_.find(input.pointer.pointer_id);
        if (now != contacts_.end())
            now->second.view.reset();
    } else {
        deliver_mouse_drag(root_, capture.live_in(root_), input.position, input.modifiers, clicks,
                           button, input.pointer);
    }
    finish(life);
}

void WebInputRouter::pointer_up(const PointerInput& page_input) {
    const PointerInput input = with_own_id(page_input);
    const auto life = life_;
    if (input.pointer.type == PointerType::mouse) {
        mouse_.release(input.position, input.button, input.modifiers);
        finish(life);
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
    if (gone(life))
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
    finish(life);
}

void WebInputRouter::cancel_contact(int id, uint16_t modifiers) {
    auto node = contacts_.extract(id);
    if (node.empty())
        return;
    const auto life = life_;
    const Contact contact = node.mapped();
    end_pointer_press(root_, contact.button, contact.pointer);
    if (contact.button == MouseButton::left) {
        PointerInput input;
        input.position = contact.position;
        input.pointer = contact.pointer;
        input.modifiers = modifiers;
        MouseEvent event = gesture_event(input, contact.button, MousePhase::release);
        event.is_cancelled = true;
        root_.dispatch_gesture_pointer_event(event);
        if (gone(life))
            return;
    }
    deliver_mouse_cancel(root_, contact.view.live_in(root_), contact.position, modifiers,
                         contact.clicks, contact.button, contact.pointer);
}

void WebInputRouter::pointer_cancel(const PointerInput& page_input) {
    const PointerInput input = with_own_id(page_input);
    const auto life = life_;
    if (input.pointer.type == PointerType::mouse)
        mouse_.cancel(input.modifiers, /*buttons_lost=*/true);
    else
        cancel_contact(input.pointer.pointer_id, input.modifiers);
    finish(life);
}

void WebInputRouter::pointer_leave() {
    if (mouse_.any_held() || !contacts_.empty())
        return;
    const auto life = life_;
    root_.simulate_hover({-1, -1});
    finish(life);
}

void WebInputRouter::wheel(Point position, float dx, float dy, uint16_t modifiers) {
    const auto life = life_;
    deliver_mouse_wheel(root_, position, dx, dy, modifiers, WheelHost{});
    finish(life);
}

PluginKeyDisposition WebInputRouter::key(std::string_view name, bool is_down, bool is_repeat,
                                         uint16_t modifiers) {
    const auto life = life_;
    if (!is_repeat && (name == "Shift" || name == "Control" || name == "Alt" || name == "Meta")) {
        deliver_modifier_keys_changed(root_, modifiers);
        if (gone(life))
            return PluginKeyDisposition::forward_to_host;
    }
    PluginKeyOffer offer;
    offer.key = {key_code(name), modifiers, is_down, is_repeat};
    // A name such as "Enter" or "Shift" is several ASCII characters. A typed
    // character is one, or a sequence that starts outside ASCII.
    offer.is_function_key = name.size() > 1 && static_cast<unsigned char>(name[0]) < 0x80;
    offer.offer_global_hook = true;
    const auto disposition = route_plugin_key(root_, offer);
    finish(life);
    return disposition;
}

bool WebInputRouter::text(const std::string& text) {
    View* focused = focused_input_under_root(root_);
    if (text.empty() || !focused || !focused->accepts_text_input())
        return false;
    const auto life = life_;
    const bool delivered = deliver_text_input(*focused, {text});
    finish(life);
    return delivered;
}

View* WebInputRouter::current_text_view() {
    View* target = focused_input_under_root(root_);
    if (target && !target->accepts_text_input())
        target = nullptr;
    if (composing_) {
        View* view = composing_view_.live_in(root_);
        if (!view || view != target) {
            composing_ = false;
            composition_ended_ = true;
            if (auto* editor = dynamic_cast<TextEditor*>(view))
                editor->unmark_text();
        }
    }
    return target;
}

WebInputRouter::TextTarget WebInputRouter::text_target() {
    View* view = current_text_view();
    return {view, std::exchange(composition_ended_, false)};
}

void WebInputRouter::compose_begin() {
    View* view = current_text_view();
    composition_ended_ = false; // The input method is at a new one already.
    composing_ = view != nullptr;
    composing_view_.set(view);
}

void WebInputRouter::compose(const std::string& marked) {
    current_text_view();
    if (!composing_)
        return;
    const auto life = life_;
    // A view that is not an editor gets the finished text only.
    if (auto* editor = dynamic_cast<TextEditor*>(composing_view_.live_in(root_)))
        editor->set_marked_text(marked, static_cast<int>(marked.size()), 0);
    finish(life);
}

void WebInputRouter::compose_end(const std::string& result) {
    current_text_view();
    composition_ended_ = false; // The input method has stopped by itself.
    if (!composing_)
        return;
    composing_ = false;
    const auto life = life_;
    text(result);
    if (gone(life))
        return;
    // Dropped, or refused by the editor's own rules: nothing of it stays.
    auto* editor = dynamic_cast<TextEditor*>(composing_view_.live_in(root_));
    if (editor && editor->has_marked_text())
        editor->set_marked_text("", 0, 0);
    finish(life);
}

void WebInputRouter::blur() {
    const auto life = life_;
    if (mouse_.any_held()) {
        mouse_.cancel(kModNone, /*buttons_lost=*/true);
        if (gone(life))
            return;
    }
    std::vector<int> ids;
    for (const auto& [id, contact] : contacts_)
        ids.push_back(id);
    for (const int id : ids) {
        cancel_contact(id, kModNone);
        if (gone(life))
            return;
    }
    // Keys released elsewhere are never reported here.
    deliver_modifier_keys_changed(root_, kModNone);
    finish(life);
}

} // namespace vellum::view::web
