#pragma once

// Routes fingers and pens to the views under them. Each pointer keeps the view
// it pressed until it lifts, so two fingers can work two controls. Free of
// Android headers, so it is tested on any host.
//
// A press is offered, in order, to an open dropdown, to an open overlay, to a
// gesture recognizer, and to the view under it.

#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <algorithm>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

namespace vellum::view {

struct TouchPoint {
    int id = 0;
    Point position;  // in the root view's coordinates
    PointerType type = PointerType::touch;
    float pressure = 0.5f;
};

/// Every call runs view, script and recognizer callbacks. One of them may
/// destroy the router, and the call then returns false without touching it.
class TouchRouter final {
public:
    explicit TouchRouter(View& root)
        : root_(root), root_alive_(root.import_binding_lifetime_token()) {}

    ~TouchRouter() {
        *alive_ = false;
        if (root_alive_.expired()) return;
        for (const auto& press : presses_) end_record(press.point);
    }

    TouchRouter(const TouchRouter&) = delete;
    TouchRouter& operator=(const TouchRouter&) = delete;

    bool any_down() const { return !presses_.empty(); }

    bool down(const TouchPoint& point, std::uint16_t modifiers) {
        const auto alive = alive_;
        View& root = root_;
        // Its last release never came.
        if (find(point.id) && !up(point, modifiers, true)) return false;
        presses_.push_back({point, modifiers, {}, false});
        note_pointer_press(root, point.position, modifiers, MouseButton::left, attributes(point));

        if (auto* combo = enabled_open_popup_in(root)) {
            float x = 0, y = 0, w = 0, h = 0;
            if (combo->dropdown_window_rect(x, y, w, h) &&
                Rect{x, y, w, h}.contains(point.position)) {
                find(point.id)->target.set(combo);
                return deliver_down(point, modifiers);
            }
        }
        const auto overlay = route_press_to_active_overlay(root, point.position);
        if (!*alive) return false;
        if (overlay.consume_press || !find(point.id)) return true;
        const bool in_overlay = overlay.routing == OverlayPressRouting::routed;
        View* target = in_overlay ? overlay.target : root.hit_test(point.position);
        if (!*alive) return false;
        Press* press = find(point.id);
        if (!target || !press) return true;
        press->target.set(target);
        ComboBox::notify_global_click(target);
        if (!*alive) return false;
        target = live_target(point.id);
        if (!target) return true;
        const bool focused = transfer_input_focus(root, target, FocusCause::pointer);
        if (!*alive) return false;
        press = find(point.id);
        if (!press) return true;
        if (!focused) {
            press->target.reset();
            return true;
        }
        // Recognizers are found by the ordinary hit test, which can reach a view
        // behind the overlay, so a press inside the overlay skips them.
        if (in_overlay) return deliver_down(point, modifiers);
        press->gestures = true;
        const bool claimed =
            should_yield_to_gesture(root, event(point, modifiers, MousePhase::press));
        if (!*alive) return false;
        press = find(point.id);
        if (!press) return true;
        if (claimed) {
            press->target.reset();
            return true;
        }
        return deliver_down(point, modifiers);
    }

    bool move(const TouchPoint& point, std::uint16_t modifiers) {
        const auto alive = alive_;
        View& root = root_;
        Press* press = find(point.id);
        // Android reports every pointer whenever one of them moves.
        if (!press || (press->point.position.x == point.position.x &&
                       press->point.position.y == point.position.y &&
                       press->point.pressure == point.pressure))
            return true;
        press->point = point;
        press->modifiers = modifiers;
        if (press->gestures) {
            const bool claimed =
                should_yield_to_gesture(root, event(point, modifiers, MousePhase::drag));
            if (!*alive) return false;
            if (claimed) {
                View* target = live_target(point.id);
                if (Press* current = find(point.id)) current->target.reset();
                hand_off(root, target, point, modifiers);
                return *alive;
            }
        }
        if (View* target = live_target(point.id))
            deliver_mouse_drag(root, target, point.position, modifiers, 1, MouseButton::left,
                               attributes(point));
        return *alive;
    }

    /// The pointer lifted, or, when `cancelled`, the system took it away. A
    /// cancelled press clicks nothing.
    bool up(const TouchPoint& point, std::uint16_t modifiers, bool cancelled) {
        const auto alive = alive_;
        View& root = root_;
        const Press* found = find(point.id);
        if (!found) return true;
        // Forgotten before any callback, so nothing a callback does can end it twice.
        const Press press = *found;
        std::erase_if(presses_, [&](const Press& p) { return p.point.id == point.id; });
        end_record(point);
        if (press.gestures) {
            auto release = event(point, modifiers, MousePhase::release);
            release.is_cancelled = cancelled;
            const bool claimed = should_yield_to_gesture(root, release);
            if (!*alive) return false;
            if (claimed) {
                hand_off(root, press.target.live_in(root), point, modifiers);
                return *alive;
            }
        }
        View* target = press.target.live_in(root);
        if (!target) return true;
        if (cancelled) {
            deliver_mouse_cancel(root, target, point.position, modifiers, 1, MouseButton::left,
                                 attributes(point));
        } else {
            MouseUpHost host;
            host.fire_click = [](const std::function<void()>& click, const std::string&,
                                 std::uint16_t) {
                if (click) click();
            };
            deliver_mouse_up(root, target, point.position, modifiers, 1, host, MouseButton::left,
                             attributes(point));
        }
        return *alive;
    }

    bool cancel_all() {
        while (!presses_.empty()) {
            const Press press = presses_.back();
            if (!up(press.point, press.modifiers, true)) return false;
        }
        return true;
    }

private:
    struct Press {
        TouchPoint point;
        std::uint16_t modifiers = 0;
        ViewCapture target;
        bool gestures = false;  // the recognizers saw this press
    };

    static PointerAttributes attributes(const TouchPoint& point) {
        return {.type = point.type, .pressure = point.pressure, .pointer_id = point.id};
    }

    static MouseEvent event(const TouchPoint& point, std::uint16_t modifiers, MousePhase phase) {
        MouseEvent event;
        event.position = point.position;
        event.window_position = point.position;
        event.button = MouseButton::left;
        event.modifiers = modifiers;
        event.pointer_id = point.id;
        event.is_down = phase != MousePhase::release;
        event.phase = phase;
        event.pointer_type = point.type;
        event.pressure = point.pressure;
        return event;
    }

    static void hand_off(View& root, View* target, const TouchPoint& point,
                         std::uint16_t modifiers) {
        if (target)
            deliver_gesture_handoff(root, target, point.position, modifiers, 1, MouseButton::left,
                                    attributes(point));
    }

    bool deliver_down(const TouchPoint& point, std::uint16_t modifiers) {
        const auto alive = alive_;
        View& root = root_;
        MouseDownHost host;
        host.should_continue = [this, alive, id = point.id] { return *alive && find(id); };
        const bool delivered =
            deliver_mouse_down(root, live_target(point.id), point.position, modifiers, 1, true,
                               MouseButton::left, host, attributes(point));
        if (!*alive) return false;
        // Refused, or the view is gone: nothing more of this pointer is delivered.
        return delivered || up(point, modifiers, true);
    }

    void end_record(const TouchPoint& point) {
        end_pointer_press(root_, MouseButton::left, attributes(point));
    }

    Press* find(int id) {
        const auto it = std::ranges::find_if(
            presses_, [&](const Press& press) { return press.point.id == id; });
        return it == presses_.end() ? nullptr : &*it;
    }

    View* live_target(int id) {
        const Press* press = find(id);
        return press ? press->target.live_in(root_) : nullptr;
    }

    View& root_;
    std::weak_ptr<const std::uint64_t> root_alive_;
    std::vector<Press> presses_;
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

}  // namespace vellum::view
