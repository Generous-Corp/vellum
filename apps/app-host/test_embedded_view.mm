// SPDX-License-Identifier: MIT
#include <vellum/app_host/application_host.hpp>

#import <QuartzCore/CADisplayLink.h>
#import <QuartzCore/CAMetalLayer.h>

#include <cmath>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <utility>
#include <vector>

// Exercise the visible-host scheduling decision without ordering a test
// window onto the developer's desktop. A request is not proof of presentation.
@interface VellumFrameTestWindow : NSWindow
@property(nonatomic) BOOL hostVisible;
@property(nonatomic) BOOL hostExposed;
@end

@implementation VellumFrameTestWindow
- (BOOL)isVisible { return self.hostVisible; }
- (NSWindowOcclusionState)occlusionState {
    return self.hostExposed ? NSWindowOcclusionStateVisible : 0;
}
@end

@interface VellumFrameTestLayer : CAMetalLayer
@property(nonatomic) NSUInteger requests;
@end

@implementation VellumFrameTestLayer
- (id<CAMetalDrawable>)nextDrawable {
    self.requests += 1;
    return [super nextDrawable];
}
@end

@interface NSView (VellumFrameTestScheduling)
- (void)startFramesAfterAttachment;
@end

// Inspect the actual tick source in the same turn as the queued wake. Waiting
// for another drawable would miss a redundant tick that draws nothing.
static bool tickSourceActive(NSView* view) {
    if (@available(macOS 14.0, *)) {
        CADisplayLink* link = [view valueForKey:@"displayLink"];
        return link != nil && !link.paused;
    }
    NSTimer* timer = [view valueForKey:@"frameTimer"];
    return timer.valid;
}

static bool checkFrameWakes(NSView* view, VellumFrameTestLayer* layer) {
    __block bool delivered = false;
    __block bool consumed = false;
    __block bool pending = false;
    // Drain AppKit's attachment notifications before isolating the geometry
    // wake. A resize queues work, then attachment consumes it synchronously.
    dispatch_async(dispatch_get_main_queue(), ^{
        [view startFramesAfterAttachment];
        const auto before = layer.requests;
        [view setFrameSize:NSMakeSize(101, 60)];
        [view startFramesAfterAttachment];
        const bool paused = !tickSourceActive(view) && layer.requests == before + 1;
        dispatch_async(dispatch_get_main_queue(), ^{
            consumed = paused && !tickSourceActive(view) && layer.requests == before + 1;
            [view setFrameSize:NSMakeSize(102, 60)];
            dispatch_async(dispatch_get_main_queue(), ^{
                pending = tickSourceActive(view);
                delivered = true;
            });
        });
    });
    const auto deadline = CFAbsoluteTimeGetCurrent() + 2.0;
    while (!delivered && CFAbsoluteTimeGetCurrent() < deadline)
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.01, true);
    if (!delivered || !consumed || !pending) {
        std::cerr << "wake delivery " << delivered << ", idle after attachment " << consumed
                  << ", active after resize " << pending << '\n';
        return false;
    }
    return true;
}

static bool checkReload(
    NSView* view, VellumFrameTestLayer* layer, const std::filesystem::path& path) {
    using namespace vellum::app_host;
    NSView* parent = view.superview;
    NSWindow* host = view.window;
    const NSRect original = view.frame;
    std::string error;
    const auto reload = [&](std::string_view state, StateObserver observer) {
        return reload_application_view(view, path, state, std::move(observer), error);
    };
    const auto move = [&](PointerPhase phase, float y) {
        return dispatch_application_pointer(view, phase, 20, y, error);
    };
    const auto key = [&](NSEventType type) {
        return [NSEvent keyEventWithType:type location:NSZeroPoint modifierFlags:0
            timestamp:0 windowNumber:host.windowNumber context:nil characters:@"a"
            charactersIgnoringModifiers:@"a" isARepeat:NO keyCode:0];
    };
    // Keep observer storage alive if the caller closes the window later.
    auto outgoing = std::make_shared<std::vector<std::string>>();
    auto incoming = std::make_shared<std::vector<std::string>>();
    if (![host makeFirstResponder:view] ||
        !reload(R"({"pressure":0.5})", [outgoing](auto data) { outgoing->emplace_back(data); }) ||
        !move(PointerPhase::down, 20)) return false;
    const auto requests = layer.requests;
    std::vector<std::uint8_t> before, after;
    if (!capture_application_view(view, before, error) ||
        reload_application_view(parent, path, {}, {}, error) ||
        reload_application_view(view, path / "missing", {}, {}, error) ||
        reload("{", {}) ||
        reload(R"({"pressure":2})", [](auto) { throw std::runtime_error("rejected model"); }) ||
        error != "rejected model" || layer.requests != requests ||
        !capture_application_view(view, after, error) || before != after ||
        !move(PointerPhase::move, 45) ||
        outgoing->back() != R"({"pressure":0.75,"held":false})") {
        std::cerr << "failed reload disturbed the mounted application: " << error << '\n';
        return false;
    }
    [view keyDown:key(NSEventTypeKeyDown)];
    if (outgoing->back() != R"({"pressure":0.75,"held":true})") return false;
    const auto held = outgoing->size();
    if (!reload(R"({"pressure":2})", [incoming](auto data) { incoming->emplace_back(data); }) ||
        outgoing->size() != held + 2 ||
        outgoing->at(held) != R"({"pressure":0.75,"held":false})" ||
        outgoing->back() != R"({"pressure":0.75,"held":false,"cancelled":true})" ||
        incoming->size() != 1 || incoming->front() != R"({"pressure":2,"held":false})" ||
        !move(PointerPhase::move, 55) || !move(PointerPhase::up, 55) ||
        layer.requests != requests + 1 || view.layer != layer ||
        host.firstResponder != view || view.superview != parent || view.window != host ||
        !NSEqualRects(view.frame, original) ||
        !capture_application_view(view, after, error) || before == after) {
        std::cerr << "reload replaced the surface or retained old input: " << error << '\n';
        return false;
    }
    [view keyUp:key(NSEventTypeKeyUp)];
    if (incoming->size() != 1 || !move(PointerPhase::down, 5) ||
        !move(PointerPhase::move, 30) || !move(PointerPhase::up, 30) ||
        incoming->back() != R"({"pressure":2.25,"held":false})" ||
        outgoing->size() != held + 2) return false;

    // Two siblings occupy the same point. The label must pass the press
    // through only while its imported pointer policy requests that behavior.
    auto taps = std::make_shared<std::vector<std::string>>();
    const auto tap = [&](std::string_view state, std::string_view expected) {
        return reload(state, [taps](auto data) { taps->emplace_back(data); }) &&
               move(PointerPhase::down, 15) && move(PointerPhase::up, 15) &&
               !taps->empty() && taps->back() == expected;
    };
    if (!tap(R"({"pressure":0,"label":"none"})", R"({"pressure":1,"held":false})") ||
        !tap(R"({"pressure":0,"label":"auto"})", R"({"pressure":0,"held":false})")) {
        std::cerr << "overlaid text intercepted the wrong press: " << error << '\n';
        return false;
    }

    // A retained accessibility action with a reused ID must not target the new field.
    constexpr auto input = R"({"pressure":0.6,"input":true})";
    const auto focus = [&]() -> NSAccessibilityCustomAction* {
        for (NSAccessibilityElement* element in view.accessibilityChildren)
            for (NSAccessibilityCustomAction* action in element.accessibilityCustomActions)
                if ([action.name isEqualToString:@"Focus"]) return action;
        return nil;
    };
    if (!reload(input, {})) return false;
    auto* old = focus();
    if (!old || !old.handler() || !reload(input, {}) || old.handler() ||
        [(id<NSTextInputClient>)view selectedRange].location != NSNotFound) return false;
    auto* current = focus();
    if (!current || !current.handler()) return false;

    // Check both preparation and a normal edit. A rejected nested pointer
    // down must not capture the next gesture or mutate the published model.
    auto notifications = std::make_shared<std::vector<std::string>>();
    __weak NSView* weakView = view;
    if (!reload(R"({"pressure":0.55})", [notifications, weakView, path](auto model) {
            notifications->emplace_back(model);
            if (notifications->size() > 2) throw std::runtime_error("recursive notification");
            std::string reason;
            if (reload_application_view(weakView, path, {}, {}, reason) ||
                reason.find("observer") == std::string::npos)
                throw std::runtime_error("observer could reload");
            reason.clear();
            if (dispatch_application_action(weakView, "adjust", R"({"deltaY":50})", reason) ||
                reason.find("observer") == std::string::npos)
                throw std::runtime_error("observer could dispatch");
            reason.clear();
            if (dispatch_application_pointer(weakView, PointerPhase::down, 20, 15, reason) ||
                reason.find("observer") == std::string::npos)
                throw std::runtime_error("observer could capture a pointer");
        }) || notifications->size() != 1 ||
        !dispatch_application_action(view, "adjust", R"({"deltaY":25})", error) ||
        !move(PointerPhase::move, 40) || !move(PointerPhase::up, 40) ||
        notifications->size() != 2 ||
        notifications->back() != R"({"pressure":0.8,"held":false})") return false;
    return reload(R"({"pressure":0.7})", {}) && view.layer == layer &&
           host.firstResponder == view && view.superview == parent;
}

int main() {
    @autoreleasepool {
        NSString* directory = [NSTemporaryDirectory()
            stringByAppendingPathComponent:NSUUID.UUID.UUIDString];
        auto* files = NSFileManager.defaultManager;
        if (![files createDirectoryAtPath:directory withIntermediateDirectories:YES
                               attributes:nil error:nullptr]) return 1;
        NSString* path = [directory stringByAppendingPathComponent:@"bundle.js"];
        NSString* bundle = @R"JS(
          (() => {
            let held = false;
            let pressure = 0;
            let keyboard = "paired";
            let label;
            let input = false;
            let cancelled = false;
            const protocol = "vellum.authoring-host.v1";
            const render = () => JSON.stringify({protocol, tree: {
              type: "view", id: "instrument", style: {width: 100, height: 60,
                backgroundColor: pressure > 1 ? "#9140dd" : "#24242a"},
              events: {press: "begin", drag: "adjust", release: "end", cancel: "cancel",
                ...(keyboard === "up" ? {} : {keyDown: "down"}),
                ...(keyboard === "down" ? {} : {keyUp: "up"})
              }, children: input ? [{type: "text-input", id: "field",
                primitiveVersion: 1, value: "test",
                events: {change: "change"}, style: {width: 80, height: 30},
                children: []
              }] : label ? [
                {type: "view", id: "pad", events: {press: "tap"}, children: [],
                  style: {x: 0, y: 0, width: 50, height: 35, backgroundColor: "#993366"}},
                {type: "text", id: "overlay", text: "One", children: [],
                  style: {x: 0, y: 0, width: 40, height: 30, pointerEvents: label}}
              ] : []
            }});
            globalThis.__vellum = {
              protocol,
              renderJSON: render,
              restoreStateJSON(raw) {
                const state = JSON.parse(raw);
                pressure = state.pressure;
                keyboard = state.keyboard ?? "paired";
                input = state.input ?? false;
                label = state.label;
                cancelled = state.cancelled ?? false;
                held = keyboard === "up";
                return render();
              },
              dispatchJSON(raw) { const {action, payload} = JSON.parse(raw);
                if (action === "adjust") pressure += payload.deltaY / 100;
                if (action === "tap") pressure += 1;
                if (action === "up") input = false;
                if (action === "cancel") cancelled = true;
                held = action === "down"; return render(); },
              snapshotStateJSON() {
                const state = {pressure, held};
                if (cancelled) state.cancelled = true;
                return JSON.stringify(state);
              }
            };
          })();
        )JS";
        if (![bundle writeToFile:path atomically:YES encoding:NSUTF8StringEncoding
                           error:nullptr]) return 1;

        const auto key = [](NSEventType type, BOOL repeat) {
            return [NSEvent keyEventWithType:type
                location:NSZeroPoint modifierFlags:0 timestamp:0 windowNumber:0
                context:nil characters:@"a" charactersIgnoringModifiers:@"a"
                isARepeat:repeat keyCode:0];
        };
        const auto verifySingleBinding = [&](const char* state,
                                             const std::vector<std::string>& expected) {
            std::vector<std::string> snapshots;
            std::string failure;
            NSView* surface = vellum::app_host::create_application_view(
                NSMakeRect(0, 0, 100, 60), path.fileSystemRepresentation, state,
                [&](auto snapshot) { snapshots.emplace_back(snapshot); }, failure);
            if (!surface) {
                std::cerr << failure << '\n';
                return false;
            }
            [surface keyDown:key(NSEventTypeKeyDown, NO)];
            [surface keyDown:key(NSEventTypeKeyDown, YES)];
            [surface keyUp:key(NSEventTypeKeyUp, NO)];
            if (snapshots != expected) {
                std::cerr << "Wrong single-binding key dispatch for " << state << '\n';
                return false;
            }
            return true;
        };
        if (!verifySingleBinding(R"({"pressure":0.75,"keyboard":"down"})",
                                 {R"({"pressure":0.75,"held":false})", R"({"pressure":0.75,"held":true})"}) ||
            !verifySingleBinding(R"({"pressure":0.75,"keyboard":"up"})",
                                 {R"({"pressure":0.75,"held":true})", R"({"pressure":0.75,"held":false})"})) {
            [files removeItemAtPath:directory error:nullptr];
            return 1;
        }

        for (const bool accessibility : {false, true}) {
            std::vector<std::string> snapshots;
            std::string failure;
            NSView* surface = vellum::app_host::create_application_view(
                NSMakeRect(0, 0, 100, 60), path.fileSystemRepresentation,
                R"({"pressure":0.75,"input":true})",
                [&](auto snapshot) { snapshots.emplace_back(snapshot); }, failure);
            if (!surface) {
                std::cerr << failure << '\n';
                return 1;
            }
            [surface keyDown:key(NSEventTypeKeyDown, NO)];
            if (accessibility) {
                NSAccessibilityCustomAction* focus = nil;
                for (NSAccessibilityElement* element in surface.accessibilityChildren) {
                    for (NSAccessibilityCustomAction* action in element.accessibilityCustomActions) {
                        if ([action.name isEqualToString:@"Focus"]) focus = action;
                    }
                }
                if (!focus || focus.handler()) {
                    std::cerr << "Accessibility focus did not reject the removed input\n";
                    return 1;
                }
            } else {
                [surface mouseDown:[NSEvent mouseEventWithType:NSEventTypeLeftMouseDown
                    location:[surface convertPoint:NSMakePoint(20, 15) toView:nil]
                    modifierFlags:0 timestamp:0 windowNumber:0 context:nil eventNumber:0
                    clickCount:1 pressure:1]];
            }
            const auto selection = [(id<NSTextInputClient>)surface selectedRange];
            if (selection.location != NSNotFound || snapshots.size() != 3 ||
                snapshots.back() != R"({"pressure":0.75,"held":false})") {
                std::cerr << "A removed input retained focus after key release\n";
                return 1;
            }
        }

        @autoreleasepool {
            const auto frame = NSMakeRect(0, 0, 100, 60);
            auto* host = [[VellumFrameTestWindow alloc]
                initWithContentRect:frame styleMask:NSWindowStyleMaskBorderless
                            backing:NSBackingStoreBuffered defer:NO];
            host.releasedWhenClosed = NO;
            NSView* container = [[NSView alloc] initWithFrame:frame];
            host.contentView = container;
            std::string failure;
            NSView* replacement = vellum::app_host::create_application_view(
                frame, path.fileSystemRepresentation, R"({"pressure":0.5})", {}, failure);
            if (!replacement) {
                std::cerr << "could not construct replacement view: " << failure << '\n';
                return 1;
            }
            auto* original = static_cast<CAMetalLayer*>(replacement.layer);
            auto* layer = [VellumFrameTestLayer layer];
            layer.device = original.device;
            layer.pixelFormat = original.pixelFormat;
            layer.framebufferOnly = original.framebufferOnly;
            replacement.layer = layer;
            const auto deferred = [&](BOOL visible, BOOL exposed, BOOL hidden, NSRect bounds) {
                host.hostVisible = visible;
                host.hostExposed = exposed;
                container.hidden = hidden;
                replacement.frame = bounds;
                [container addSubview:replacement];
                const bool isDeferred = layer.requests == 0 && tickSourceActive(replacement) &&
                                      NSIsEmptyRect(replacement.bounds) == NSIsEmptyRect(bounds);
                if (!isDeferred)
                    std::cerr << "bounds: " << replacement.bounds.size.width << "x"
                              << replacement.bounds.size.height << ", requests: " << layer.requests
                              << ", active: " << tickSourceActive(replacement) << '\n';
                [replacement removeFromSuperview];
                return isDeferred;
            };
            // The initializer stores its host mode in this flag. Exercise both
            // branches on the same real view without activating an application.
            if (![[replacement valueForKey:@"embedded"] boolValue]) return 1;
            [replacement setValue:@NO forKey:@"embedded"];
            if (!deferred(YES, YES, NO, frame)) {
                std::cerr << "standalone attachment did not wait for a tick\n";
                return 1;
            }
            [replacement setValue:@YES forKey:@"embedded"];
            replacement.hidden = YES;
            if (!deferred(YES, YES, NO, frame)) {
                std::cerr << "a hidden editor did not defer the first frame\n";
                return 1;
            }
            replacement.hidden = NO;
            if (!deferred(NO, YES, NO, frame)) {
                std::cerr << "an unordered host did not defer the first frame\n";
                return 1;
            }
            if (!deferred(YES, NO, NO, frame)) {
                std::cerr << "an occluded host did not defer the first frame\n";
                return 1;
            }
            if (!deferred(YES, YES, YES, frame)) {
                std::cerr << "a hidden ancestor did not defer the first frame\n";
                return 1;
            }
            if (!deferred(YES, YES, NO, NSMakeRect(0, 0, 0, 60))) {
                std::cerr << "empty bounds did not defer the first frame\n";
                return 1;
            }
            replacement.frame = frame;
            [container addSubview:replacement];
            if (layer.requests != 1) {
                std::cerr << "reattached view deferred its first drawable until a later tick\n";
                return 1;
            }
            [replacement removeFromSuperview];
            NSView* fresh = vellum::app_host::create_application_view(
                frame, path.fileSystemRepresentation, R"({"pressure":0.7})", {}, failure);
            if (!fresh) return 1;
            auto* cold = [VellumFrameTestLayer layer];
            cold.device = original.device;
            cold.pixelFormat = original.pixelFormat;
            cold.framebufferOnly = original.framebufferOnly;
            fresh.layer = cold;
            [container addSubview:fresh];
            if (cold.requests != 1) {
                std::cerr << "new view deferred its first drawable until a later tick\n";
                return 1;
            }
            if (!checkReload(fresh, cold, path.fileSystemRepresentation)) {
                std::cerr << "embedded reload did not preserve the native editor contract\n";
                return 1;
            }
            if (!checkFrameWakes(fresh, cold)) return 1;
            host.hostVisible = NO;
            host.hostExposed = NO;
            [fresh removeFromSuperview];
            [host close];
        }

        std::vector<std::string> observed;
        std::string error;
        NSView* view = vellum::app_host::create_application_view(
            NSMakeRect(0, 0, 100, 60), path.fileSystemRepresentation,
            R"({"pressure":0.75})", [&](auto snapshot) { observed.emplace_back(snapshot); }, error);
        [files removeItemAtPath:directory error:nullptr];
        if (!view) {
            std::cerr << error << '\n';
            return 1;
        }
        NSView* parent = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 100, 60)];
        [parent addSubview:view];
        [view keyDown:key(NSEventTypeKeyDown, NO)];
        [view keyDown:key(NSEventTypeKeyDown, YES)];
        [view keyUp:key(NSEventTypeKeyUp, NO)];
        const auto keySnapshots = observed;
        const auto mouse = [&](NSEventType type, CGFloat y) {
            return [NSEvent mouseEventWithType:type
                location:[view convertPoint:NSMakePoint(20, y) toView:nil]
                modifierFlags:0 timestamp:0 windowNumber:0 context:nil eventNumber:0
                clickCount:1 pressure:1];
        };
        [view mouseDown:mouse(NSEventTypeLeftMouseDown, 20)];
        const auto pressed = observed.size();
        [view mouseMoved:mouse(NSEventTypeMouseMoved, 50)];
        if (observed.size() != pressed) {
            std::cerr << "hover mutated captured drag: " << observed.back() << '\n';
            return 1;
        }
        [view mouseDragged:mouse(NSEventTypeLeftMouseDragged, 25)];
        if (observed.size() != pressed + 1 || observed.back() != R"({"pressure":0.8,"held":false})") {
            std::cerr << "wrong drag delta: " << observed.back() << '\n';
            return 1;
        }
        [view mouseUp:mouse(NSEventTypeLeftMouseUp, 25)];
        using vellum::app_host::PointerPhase;
        const auto pointer = [&](PointerPhase phase, float y) {
            return vellum::app_host::dispatch_application_pointer(view, phase, 20, y, error);
        };
        std::vector<std::uint8_t> png;
        std::vector<std::uint8_t> changedPng;
        if (!vellum::app_host::capture_application_view(view, png, error) ||
            png.size() < 8 || png[0] != 0x89U || png[1] != 'P' || png[2] != 'N' || png[3] != 'G' ||
            !pointer(PointerPhase::down, 20) || !pointer(PointerPhase::move, 45) ||
            !pointer(PointerPhase::up, 45) ||
            observed.back() != R"({"pressure":1.05,"held":false})" ||
            !vellum::app_host::capture_application_view(view, changedPng, error) || changedPng == png ||
            !pointer(PointerPhase::down, 20)) {
            std::cerr << "Embedded capture or pointer automation failed: " << error << '\n';
            return 1;
        }
        const auto beforeCancel = observed.size();
        [view performSelector:@selector(windowResignedKey:) withObject:nil];
        if (observed.size() != beforeCancel + 1 ||
            observed.back() != R"({"pressure":1.05,"held":false,"cancelled":true})") {
            std::cerr << "window deactivation did not cancel pointer capture\n";
            return 1;
        }
        if (!pointer(PointerPhase::move, 45) || observed.size() != beforeCancel + 1) {
            std::cerr << "pointer capture survived window deactivation\n";
            return 1;
        }
        const auto beforeAction = observed.size();
        if (vellum::app_host::dispatch_application_action(parent, "adjust", "null", error) ||
            observed.size() != beforeAction ||
            !vellum::app_host::dispatch_application_action(view, "adjust", R"({"deltaY":25})", error) ||
            observed.size() != beforeAction + 1 ||
            observed.back() != R"({"pressure":1.3,"held":false,"cancelled":true})") {
            std::cerr << "Embedded host action did not publish the updated model: " << error << '\n';
            return 1;
        }

        NSWindow* window = [[NSWindow alloc]
            initWithContentRect:NSMakeRect(0, 0, 100, 60)
                      styleMask:NSWindowStyleMaskBorderless
                        backing:NSBackingStoreBuffered
                          defer:NO];
        // ARC owns the window; the AppKit default would release it again on close.
        window.releasedWhenClosed = NO;
        [window setContentView:parent];
        // A window that was never ordered in ignores sendEvent:. Check
        // AppKit's activation decision on the hit view before replaying.
        const auto hostMouse = [&](NSEventType type, CGFloat y) {
            return [NSEvent mouseEventWithType:type
                location:[view convertPoint:NSMakePoint(20, y) toView:nil]
                modifierFlags:0 timestamp:NSProcessInfo.processInfo.systemUptime
                windowNumber:window.windowNumber context:nil eventNumber:1
                clickCount:1 pressure:type == NSEventTypeLeftMouseUp ? 0 : 1];
        };
        auto* firstPress = hostMouse(NSEventTypeLeftMouseDown, 20);
        NSView* target = [parent hitTest:firstPress.locationInWindow];
        if (window.isKeyWindow || window.isVisible || target != view ||
            ![target acceptsFirstMouse:firstPress] || [parent acceptsFirstMouse:firstPress]) {
            std::cerr << "embedded editor rejected the first press in a non-key window\n";
            return 1;
        }
        auto* otherPress = hostMouse(NSEventTypeRightMouseDown, 20);
        if ([target acceptsFirstMouse:otherPress] != [parent acceptsFirstMouse:otherPress]) {
            std::cerr << "embedded editor intercepted a secondary activation press\n";
            return 1;
        }
        [target setValue:@NO forKey:@"embedded"];
        if ([target acceptsFirstMouse:firstPress] != [parent acceptsFirstMouse:firstPress] ||
            [target acceptsFirstMouse:otherPress] != [parent acceptsFirstMouse:otherPress]) {
            std::cerr << "standalone editor intercepted an activation press\n";
            return 1;
        }
        [target setValue:@YES forKey:@"embedded"];
        [target mouseDown:firstPress];
        [target mouseDragged:hostMouse(NSEventTypeLeftMouseDragged, 25)];
        [target mouseUp:hostMouse(NSEventTypeLeftMouseUp, 25)];
        [target mouseDragged:hostMouse(NSEventTypeLeftMouseDragged, 35)];
        if (observed.back() != R"({"pressure":1.35,"held":false,"cancelled":true})" ||
            window.isVisible) {
            std::cerr << "first drag did not reach the embedded editor: " << observed.back() << '\n';
            return 1;
        }
        [view setFrameSize:NSMakeSize(140, 80)];
        CAMetalLayer* layer = static_cast<CAMetalLayer*>(view.layer);
        const CGFloat scale = window.backingScaleFactor;
        if (layer == nil || std::abs(layer.drawableSize.width - 140 * scale) > 0.5 ||
            std::abs(layer.drawableSize.height - 80 * scale) > 0.5) {
            std::cerr << "embedded surface did not follow a host resize\n";
            return 1;
        }
        [window setContentView:nil];
        [window close];
        if (keySnapshots != std::vector<std::string>{
                R"({"pressure":0.75,"held":false})",
                R"({"pressure":0.75,"held":true})",
                R"({"pressure":0.75,"held":false})"}) {
            for (const auto& snapshot : observed) std::cerr << snapshot << '\n';
            return 1;
        }
    }
    return 0;
}
