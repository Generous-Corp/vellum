#include <TargetConditionals.h>

#if TARGET_OS_IOS

#include "ios_touch_view.hpp"

#include <cstdio>
#include <exception>
#include <functional>
#include <string>
#include <unordered_map>
#include <vellum/view/pointer_dispatch.hpp>

namespace {

// Build a MouseEvent in ROOT space from a UITouch. `position` is overwritten
// with target-local coords by the caller; `window_position` stays root-space
// (the bridge maps it to clientX/Y, which web-compat mirrors into pageX/Y for
// OrbitControls' touch path).
vellum::view::MouseEvent ios_mouse_event_from_touch(
        UIView* view, UITouch* touch, int pointer_id, bool is_down,
        vellum::view::Point (^xform)(vellum::view::Point)) {
    CGPoint loc = [touch locationInView:view];
    vellum::view::Point pt{static_cast<float>(loc.x), static_cast<float>(loc.y)};
    if (xform) pt = xform(pt);  // host-space → root-space (inverse design viewport)
    vellum::view::MouseEvent me;
    me.position = pt;
    me.window_position = pt;
    me.button = vellum::view::MouseButton::left;
    me.pointer_id = pointer_id;
    me.is_down = is_down;
    me.modifiers = 0x8000;
    if (touch.maximumPossibleForce > 0)
        me.pressure = static_cast<float>(touch.force / touch.maximumPossibleForce);
    if (touch.type == UITouchTypePencil) {
        me.pointer_type = vellum::view::PointerType::pen;
        me.altitude_angle = static_cast<float>(touch.altitudeAngle);
        me.azimuth_angle = static_cast<float>([touch azimuthAngleInView:view]);
    } else {
        me.pointer_type = vellum::view::PointerType::touch;
    }
    return me;
}

}  // namespace

@implementation VellumTouchView {
    // Stable per-UITouch pointer ids (OrbitControls keys its pinch dolly on two
    // distinct touch pointerIds, so the SAME finger must keep the SAME id across
    // moves).
    std::unordered_map<void*, int> _touchIdMap;
    int _nextTouchId;
    // Per-pointer drag target captured at touchesBegan and reused for that
    // pointer's moves/ends, so a finger that drifts off the canvas still routes
    // to the gesture owner (mirrors the mac plugin host's _dragTarget, but
    // per-pointer for multi-touch).
    std::unordered_map<int, vellum::view::ViewCapture> _dragTargets;
}

- (instancetype)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) self.multipleTouchEnabled = YES;
    return self;
}

- (void)dealloc {
    self.pointTransform = nil;
    [super dealloc];
}

- (int)stableIdForTouch:(UITouch*)touch {
    void* key = (__bridge void*)touch;
    auto it = _touchIdMap.find(key);
    if (it != _touchIdMap.end()) return it->second;
    int newId = _nextTouchId++;
    _touchIdMap[key] = newId;
    return newId;
}
- (void)removeTouchId:(UITouch*)touch {
    // The finger is up. After a recognizer took the touch, no release was delivered
    // that would end the press.
    if (self.rootView)
        vellum::view::end_pointer_press(*self.rootView, vellum::view::MouseButton::left,
                                        {.pointer_id = [self stableIdForTouch:touch]});
    _touchIdMap.erase((__bridge void*)touch);
    if (_touchIdMap.empty()) _nextTouchId = 0;
}

// A recognizer took the pointer, so the view that got the press must see it end.
- (void)handOffTouch:(int)pid at:(const vellum::view::MouseEvent&)event {
    auto it = _dragTargets.find(pid);
    if (it == _dragTargets.end()) return;
    vellum::view::View* root = self.rootView;
    vellum::view::View* target = root ? it->second.live_in(*root) : nullptr;
    _dragTargets.erase(it);
    if (target)
        vellum::view::deliver_gesture_handoff(
            *root, target, event.window_position, event.modifiers,
            static_cast<int>(event.click_count), vellum::view::MouseButton::left,
            {.type = event.pointer_type, .pressure = event.pressure, .pointer_id = pid,
             .altitude_angle = event.altitude_angle, .azimuth_angle = event.azimuth_angle});
}

// ── Touch → Vellum View hit_test + JS pointer/mouse dispatch ──────────────────
// Mirrors the mac editor host's pointer handlers: hit_test on
// down, capture a per-pointer drag target, fire on_mouse_event (→ JS
// pointerdown/up) + on_pointer_move (→ JS pointermove with full identity), and
// bubble to ancestors that registered handlers. JS handlers reach into the
// bridge and CAN throw across this ObjC frame, so each dispatch is wrapped in
// try/catch exactly as the mac host does.
- (void)touchesBegan:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    for (UITouch* touch in touches) {
      vellum::view::View* root = self.rootView;
      if (!root) return;
      try {
        const int pid = [self stableIdForTouch:touch];
        auto me = ios_mouse_event_from_touch(self, touch, pid, /*is_down=*/true,
                                             self.pointTransform);
        me.phase = vellum::view::MousePhase::press;
        if (vellum::view::should_yield_to_gesture(*root, me)) continue;
        if (!self.rootView) return;
        vellum::view::View* target = root->hit_test(me.window_position);
        if (!target) continue;
        auto& capture = _dragTargets[pid];
        capture.set(target);
        if (target->focusable()) target->claim_input_focus();
        if (!self.rootView) return;
        target = capture.live_in(*root);
        if (!target) { _dragTargets.erase(pid); continue; }
        const vellum::view::PointerAttributes pointer{
            .type = me.pointer_type,
            .pressure = me.pressure,
            .pointer_id = pid,
            .altitude_angle = me.altitude_angle,
            .azimuth_angle = me.azimuth_angle,
        };
        if (!vellum::view::deliver_mouse_down(
                *root, target, me.window_position, me.modifiers,
                static_cast<int>(me.click_count), true,
                vellum::view::MouseButton::left, {}, pointer))
            _dragTargets.erase(pid);
      } catch (const std::exception& e) {
        std::fprintf(stderr, "[ios-touch] touchesBegan handler threw: %s\n", e.what());
      } catch (...) {
        std::fprintf(stderr, "[ios-touch] touchesBegan handler threw (unknown)\n");
      }
    }
    if (self.rootView) self.rootView->request_repaint();
}

- (void)touchesMoved:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    for (UITouch* touch in touches) {
      vellum::view::View* root = self.rootView;
      if (!root) return;
      try {
        const int pid = [self stableIdForTouch:touch];
        auto me = ios_mouse_event_from_touch(self, touch, pid, /*is_down=*/true,
                                             self.pointTransform);
        me.phase = vellum::view::MousePhase::drag;
        if (vellum::view::should_yield_to_gesture(*root, me)) {
            [self handOffTouch:pid at:me];
            continue;
        }
        if (!self.rootView) return;
        auto it = _dragTargets.find(pid);
        if (it == _dragTargets.end()) continue;
        vellum::view::View* target = it->second.live_in(*root);
        if (!target) { _dragTargets.erase(it); continue; }
        const vellum::view::PointerAttributes pointer{
            .type = me.pointer_type,
            .pressure = me.pressure,
            .pointer_id = pid,
            .altitude_angle = me.altitude_angle,
            .azimuth_angle = me.azimuth_angle,
        };
        vellum::view::deliver_mouse_drag(
            *root, target, me.window_position, me.modifiers,
            static_cast<int>(me.click_count), vellum::view::MouseButton::left,
            pointer);
        // The handler may have closed the host and destroyed the tree.
        if (!self.rootView) return;
        it = _dragTargets.find(pid);
        if (it != _dragTargets.end() && !it->second.live_in(*root)) _dragTargets.erase(it);
      } catch (const std::exception& e) {
        std::fprintf(stderr, "[ios-touch] touchesMoved handler threw: %s\n", e.what());
      } catch (...) {
        std::fprintf(stderr, "[ios-touch] touchesMoved handler threw (unknown)\n");
      }
    }
    if (self.rootView) self.rootView->request_repaint();
}

- (void)touchesEnded:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [self finishTouches:touches cancelled:NO];
}
- (void)touchesCancelled:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [self finishTouches:touches cancelled:YES];
}

- (void)finishTouches:(NSSet<UITouch *> *)touches cancelled:(BOOL)cancelled {
    for (UITouch* touch in touches) {
      vellum::view::View* root = self.rootView;
      try {
        const int pid = [self stableIdForTouch:touch];
        auto it = _dragTargets.find(pid);
        const auto live_target = [&]() -> vellum::view::View* {
            if (!root) return nullptr;
            auto current = _dragTargets.find(pid);
            return current == _dragTargets.end()
                       ? nullptr
                       : current->second.live_in(*root);
        };
        vellum::view::View* target =
            (root && it != _dragTargets.end()) ? live_target() : nullptr;
        if (root) {
            auto gesture_me = ios_mouse_event_from_touch(self, touch, pid, /*is_down=*/false,
                                                        self.pointTransform);
            gesture_me.is_cancelled = cancelled;
            gesture_me.phase = vellum::view::MousePhase::release;
            if (vellum::view::should_yield_to_gesture(*root, gesture_me)) {
                [self handOffTouch:pid at:gesture_me];
                [self removeTouchId:touch];
                continue;
            }
            root = self.rootView;
            target = live_target();
        }
        if (root && target) {
            auto me = ios_mouse_event_from_touch(self, touch, pid, /*is_down=*/false,
                                                 self.pointTransform);
            me.is_cancelled = cancelled;
            me.phase = vellum::view::MousePhase::release;
            const vellum::view::PointerAttributes pointer{
                .type = me.pointer_type,
                .pressure = me.pressure,
                .pointer_id = pid,
                .altitude_angle = me.altitude_angle,
                .azimuth_angle = me.azimuth_angle,
            };
            if (cancelled) {
                vellum::view::deliver_mouse_cancel(
                    *root, target, me.window_position, me.modifiers,
                    static_cast<int>(me.click_count),
                    vellum::view::MouseButton::left, pointer);
            } else {
                vellum::view::MouseUpHost host;
                host.fire_click = [](const std::function<void()>& click, const std::string&, uint16_t) {
                    if (click) click();
                };
                vellum::view::deliver_mouse_up(
                    *root, target, me.window_position, me.modifiers,
                    static_cast<int>(me.click_count), host,
                    vellum::view::MouseButton::left, pointer);
            }
        }
        _dragTargets.erase(pid);
        [self removeTouchId:touch];
      } catch (const std::exception& e) {
        std::fprintf(stderr, "[ios-touch] touchesEnded handler threw: %s\n", e.what());
      } catch (...) {
        std::fprintf(stderr, "[ios-touch] touchesEnded handler threw (unknown)\n");
      }
    }
    // A click can close the editor, which clears rootView.
    if (self.rootView) self.rootView->request_repaint();
}

@end

#endif  // TARGET_OS_IOS
