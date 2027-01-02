#include <TargetConditionals.h>

#if TARGET_OS_IOS

#include "ios_touch_view.hpp"

#include <cstdio>
#include <exception>
#include <functional>
#include <algorithm>
#include <string>
#include <vector>
#include <unordered_map>
#include <unordered_set>
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view_lifecycle.hpp>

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
    // Pointers whose press was offered to the gesture recognizers. An open dropdown
    // or overlay keeps its touches from recognizers on the views underneath.
    std::unordered_set<int> _gesturePointers;
    NSArray* _vellumAccessibilityElements;  // VellumAccessibilityElement or UIView
}

- (instancetype)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.multipleTouchEnabled = YES;
        _vellumAccessibilityElements = nil;
        self.rootToViewTransform = nil;
        // An app gets the first, an app extension the second. Both end with the view.
        for (NSNotificationName name in @[ UISceneDidActivateNotification, NSExtensionHostDidBecomeActiveNotification ])
            [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(becameActive:) name:name object:nil];
    }
    return self;
}

- (void)becameActive:(NSNotification*)notification {
    const vellum::view::EditorCallScope call;
    if ([notification.object isKindOfClass:[UIScene class]] &&
        notification.object != self.window.windowScene)
        return;
    if (self.onActive) self.onActive();
}

- (void)dealloc {
    [_vellumAccessibilityElements release];
    _vellumAccessibilityElements = nil;  // UIKit removes the subviews after this
    self.pointTransform = nil;
    self.rootToViewTransform = nil;
    self.onActive = nil;
    [super dealloc];
}

// ── UIAccessibilityContainer ────────────────────────────────────────────
// Both CPU and Metal plug-in editor views derive from VellumTouchView. The
// standalone iOS window host has its own subclass implementation, while this
// common implementation keeps an embedded AUv3 editor on the same VoiceOver
// bridge and traversal order.
- (BOOL)isAccessibilityElement {
    return NO;
}

- (void)setRootView:(vellum::view::View*)rootView {
    if (_rootView == rootView) return;
    _rootView = rootView;
    if ([self refreshVellumAccessibilityElements])
        UIAccessibilityPostNotification(UIAccessibilityLayoutChangedNotification, nil);
}

- (NSArray *)accessibilityElements {
    [self refreshVellumAccessibilityElements];
    return _vellumAccessibilityElements ?: @[];
}

// The controls of the tree first, then the native views an editor attached on
// top of them. UIKit asks only this list, so a view missing here is unreachable.
- (BOOL)refreshVellumAccessibilityElements {
    NSMutableArray* next = [NSMutableArray array];
    if (self.rootView)
        [next addObjectsFromArray:vellum::view::create_accessibility_elements(*self.rootView, self)];
    for (UIView* child in self.subviews)
        if (!child.hidden && child.alpha > 0 && !child.accessibilityElementsHidden) [next addObject:child];
    NSArray* previous = _vellumAccessibilityElements ?: @[];
    const BOOL changed = !vellum::view::accessibility_elements_have_same_views(previous, next);
    if (changed) {
        [_vellumAccessibilityElements release];
        _vellumAccessibilityElements = [next retain];
    }
    return changed;
}

// The list keeps its entries alive, so a detached view leaves it at once.
- (void)willRemoveSubview:(UIView*)subview {
    [super willRemoveSubview:subview];
    if (![_vellumAccessibilityElements containsObject:subview]) return;
    NSMutableArray* rest = [_vellumAccessibilityElements mutableCopy];
    [rest removeObjectIdenticalTo:subview];
    [_vellumAccessibilityElements release];
    _vellumAccessibilityElements = rest;
    UIAccessibilityPostNotification(UIAccessibilityLayoutChangedNotification, nil);
}

- (NSInteger)accessibilityElementCount {
    return [[self accessibilityElements] count];
}

- (id)accessibilityElementAtIndex:(NSInteger)index {
    NSArray* elements = [self accessibilityElements];
    if (index >= 0 && index < (NSInteger)elements.count) return elements[index];
    return nil;
}

- (NSInteger)indexOfAccessibilityElement:(id)element {
    return [[self accessibilityElements] indexOfObject:element];
}

- (void)layoutSubviews {
    [super layoutSubviews];
    if ([self refreshVellumAccessibilityElements])
        UIAccessibilityPostNotification(UIAccessibilityLayoutChangedNotification, nil);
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

// What an open dropdown or overlay does with a press. Both paint above the tree, so
// hit_test alone would find the view underneath. Sets `target` when one takes it.
// Returns NO when the press must go no further.
- (BOOL)routeToOverlay:(vellum::view::Point)point target:(vellum::view::View**)target {
    vellum::view::View* root = self.rootView;
    if (auto* combo = vellum::view::enabled_open_popup_in(*root)) {
        float x = 0, y = 0, w = 0, h = 0;
        if (combo->dropdown_window_rect(x, y, w, h) &&
            vellum::view::Rect{x, y, w, h}.contains(point)) {
            *target = combo;
            return YES;
        }
    }
    // This can dismiss an overlay, and the app may close the editor in response.
    const auto overlay = vellum::view::route_press_to_active_overlay(*root, point);
    if (!self.rootView || overlay.consume_press) return NO;
    if (overlay.routing == vellum::view::OverlayPressRouting::routed) *target = overlay.target;
    return YES;
}

// ── Touch → Vellum View hit_test + JS pointer/mouse dispatch ──────────────────
// Mirrors the mac editor host's pointer handlers: hit_test on
// down, capture a per-pointer drag target, fire on_mouse_event (→ JS
// pointerdown/up) + on_pointer_move (→ JS pointermove with full identity), and
// bubble to ancestors that registered handlers. JS handlers reach into the
// bridge and CAN throw across this ObjC frame, so each dispatch is wrapped in
// try/catch exactly as the mac host does. A handler may also close the host, which lets
// go of this view, so each method keeps the view until the caller's pool drains.
- (void)touchesBegan:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];
    for (UITouch* touch in touches) {
      vellum::view::View* root = self.rootView;
      if (!root) return;
      try {
        const int pid = [self stableIdForTouch:touch];
        auto me = ios_mouse_event_from_touch(self, touch, pid, /*is_down=*/true,
                                             self.pointTransform);
        me.phase = vellum::view::MousePhase::press;
        vellum::view::View* target = nullptr;
        if (![self routeToOverlay:me.window_position target:&target]) continue;
        if (!target) {
            _gesturePointers.insert(pid);
            if (vellum::view::should_yield_to_gesture(*root, me)) continue;
            if (!self.rootView) return;
            target = root->hit_test(me.window_position);
        }
        if (!target) continue;
        auto& capture = _dragTargets[pid];
        capture.set(target);
        // Closes an open dropdown that this press is outside of.
        vellum::view::ComboBox::notify_global_click(target);
        if (!self.rootView) return;
        target = capture.live_in(*root);
        if (!target) { _dragTargets.erase(pid); continue; }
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
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];
    for (UITouch* touch in touches) {
      vellum::view::View* root = self.rootView;
      if (!root) return;
      try {
        const int pid = [self stableIdForTouch:touch];
        auto me = ios_mouse_event_from_touch(self, touch, pid, /*is_down=*/true,
                                             self.pointTransform);
        me.phase = vellum::view::MousePhase::drag;
        if (_gesturePointers.count(pid) && vellum::view::should_yield_to_gesture(*root, me)) {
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
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];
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
        if (root && _gesturePointers.erase(pid)) {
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
    if (self.rootView) {
        self.rootView->request_repaint();
        if ([self refreshVellumAccessibilityElements])
            UIAccessibilityPostNotification(UIAccessibilityLayoutChangedNotification, nil);
    }
}

@end

@implementation VellumCpuTouchView {
    CADisplayLink* _displayLink;
}

- (void)syncDisplayLink {
    const bool wants_frames =
        self.rootView && self.rootView->has_time_driven_gestures();
    if (wants_frames) {
        if (_displayLink) return;
        _displayLink = [CADisplayLink displayLinkWithTarget:self
                                               selector:@selector(gestureTick:)];
        [_displayLink addToRunLoop:[NSRunLoop mainRunLoop]
                          forMode:NSRunLoopCommonModes];
        return;
    }
    if (_displayLink) {
        [_displayLink invalidate];
        _displayLink = nil;
    }
}

- (void)gestureTick:(CADisplayLink*)link {
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];  // the display link may hold the last reference
    (void)link;
    if (!self.rootView) {
        [self syncDisplayLink];
        return;
    }
    self.rootView->advance_gesture_recognizers();
    [self setNeedsDisplay];
    [self syncDisplayLink];
}

- (void)touchesBegan:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesBegan:touches withEvent:event];
    [self syncDisplayLink];
    [self setNeedsDisplay];
}
- (void)touchesMoved:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesMoved:touches withEvent:event];
    [self syncDisplayLink];
    [self setNeedsDisplay];
}
- (void)touchesEnded:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesEnded:touches withEvent:event];
    [self syncDisplayLink];
    [self setNeedsDisplay];
}
- (void)touchesCancelled:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesCancelled:touches withEvent:event];
    [self syncDisplayLink];
    [self setNeedsDisplay];
}
@end

#endif  // TARGET_OS_IOS
