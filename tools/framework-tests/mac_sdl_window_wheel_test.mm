// What a wheel turn does in the SDL window on macOS, against the plug-in
// editor's window. SDL reports a trackpad and a mouse wheel in the same unit
// and does not say which it was, so the host looks at the AppKit event behind
// it. The real host runs its own event loop here, in a window that is never
// shown, and real scroll events travel through NSApplication's queue and SDL.

// timing-stress-exempt: the loop is counted in ticks; no check depends on how long anything took.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/sdl_window_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace {

using namespace vellum::view;

// Undocumented, and what NSEvent.directionInvertedFromDevice reads.
constexpr auto kInvertedFromDevice = static_cast<CGEventField>(137);

NSEvent* scroll_event(bool trackpad, bool natural, int up, int left) {
    CGEventRef cg = CGEventCreateScrollWheelEvent2(
        nullptr, trackpad ? kCGScrollEventUnitPixel : kCGScrollEventUnitLine, 2, up, left, 0);
    if (!cg) return nil;
    CGEventSetIntegerValueField(cg, kInvertedFromDevice, natural ? 1 : 0);
    NSEvent* event = [NSEvent eventWithCGEvent:cg];
    CFRelease(cg);
    return event;
}

// A root whose one child hears every wheel event.
struct Scene {
    View root;
    std::vector<MouseEvent> heard;
    Scene() {
        root.set_bounds({0, 0, 240, 160});
        auto child = std::make_unique<View>();
        child->on_pointer_event = [this](const MouseEvent& event) {
            if (event.is_wheel) heard.push_back(event);
        };
        framework_test::place(*child, {0, 0, 240, 160});
        root.add_child(std::move(child));
    }
};

NSWindow* sdl_window(NSString* title) {
    for (NSWindow* window in NSApp.windows)
        if ([window.title isEqualToString:title]) return window;
    return nil;
}

// Runs the SDL window's loop until it has handled `events`, and returns what
// the views heard.
std::vector<MouseEvent> through_sdl(NSArray<NSEvent*>* events) {
    // AppKit may still list the window of an earlier call.
    static int calls = 0;
    const std::string title = "vellum-sdl-wheel-test-" + std::to_string(++calls);
    Scene scene;
    SdlWindowHost::Options options;
    options.title = title;
    options.width = 240;
    options.height = 160;
    options.visible = false;
    auto host = SdlWindowHost::create(scene.root, options);
    CHECK(host != nullptr);
    if (!host) return {};
    NSWindow* window = sdl_window(@(title.c_str()));
    CHECK(window != nil);
    if (window == nil) return {};
    // The window server gives a scroll event the window under the pointer. A
    // window that is not on the screen has none, so the last step is made here,
    // from inside -[NSApplication sendEvent:].
    id monitor = [NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskScrollWheel
                                                       handler:^NSEvent*(NSEvent* event) {
                                                           [window.contentView scrollWheel:event];
                                                           return nil;
                                                       }];
    int ticks = 0;
    host->set_idle_callback([&] {
        ++ticks;
        if (ticks == 2)
            for (NSEvent* event in events) [NSApp postEvent:event atStart:NO];
        if (ticks >= 6) [window.delegate windowShouldClose:window];
        if (ticks == 600) {
            std::fprintf(stderr, "the SDL loop does not end\n");
            std::_Exit(1);
        }
    });
    host->run_event_loop();
    CHECK(ticks >= 6);
    CHECK(!window.visible);
    [NSEvent removeMonitor:monitor];
    host.reset();
    return scene.heard;
}

std::optional<MouseEvent> through_the_editor(NSEvent* event) {
    Scene scene;
    PluginViewHost::Options options;
    options.size = {240, 160};
    options.use_gpu = false;
    auto host = PluginViewHost::create(scene.root, options);
    CHECK(host != nullptr);
    if (!host) return std::nullopt;
    // An event without a window has its position in screen coordinates, and the
    // view is in no window either.
    CGEventRef cg = CGEventCreateCopy(event.CGEvent);
    CGEventSetLocation(cg, CGPointMake(120, NSScreen.screens.firstObject.frame.size.height - 80));
    [(__bridge NSView*)host->native_handle() scrollWheel:[NSEvent eventWithCGEvent:cg]];
    CFRelease(cg);
    host.reset();
    CHECK(scene.heard.size() == 1);
    return scene.heard.empty() ? std::nullopt : std::optional(scene.heard.front());
}

bool near_value(float a, float b) { return std::abs(a - b) < 0.01f; }

// With "natural" scrolling the system has already turned the values over, so
// the same values scroll the same way whatever the setting is.
FRAMEWORK_TEST(a_wheel_turn_scrolls_the_sdl_window_like_the_editor_window) {
    for (const bool natural : {false, true}) {
        for (const bool trackpad : {false, true}) {
            NSEvent* event = scroll_event(trackpad, natural, 3, 2);
            CHECK(event != nil);
            // The event is what the case says it is.
            CHECK(event.hasPreciseScrollingDeltas == trackpad);
            CHECK(event.directionInvertedFromDevice == natural);
            const auto expected = through_the_editor(event);
            const auto heard = through_sdl(@[ event ]);
            CHECK(heard.size() == 1);
            if (heard.size() != 1 || !expected) continue;
            CHECK(heard[0].scroll_precise == trackpad);
            CHECK(near_value(heard[0].scroll_pixels_y(160), expected->scroll_pixels_y(160)));
            CHECK(near_value(heard[0].scroll_pixels_y(160), trackpad ? -3.0f : -120.0f));
            CHECK(near_value(heard[0].scroll_pixels_x(240), expected->scroll_pixels_x(240)));
            // Fingers or wheel to the right show what lies to the left.
            CHECK(near_value(heard[0].scroll_pixels_x(240), trackpad ? -2.0f : -80.0f));
        }
    }
}

// SDL queues all of them before the host reads one, and by then the current
// AppKit event is the last.
FRAMEWORK_TEST(each_wheel_event_of_a_burst_keeps_its_own_kind) {
    const auto heard = through_sdl(@[
        scroll_event(true, false, 10, 0), scroll_event(false, false, 1, 0),
        scroll_event(true, false, 10, 0), scroll_event(true, false, -5, 0)
    ]);
    CHECK(heard.size() == 4);
    if (heard.size() != 4) return;
    // The first two look the same to SDL: 1.
    const float expected[] = {-10, -40, -10, 5};
    for (int i = 0; i < 4; ++i) CHECK(near_value(heard[i].scroll_pixels_y(160), expected[i]));
}

} // namespace

int main() {
    // No Dock icon, no focus taken.
    setenv("SDL_MAC_BACKGROUND_APP", "1", 1);
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        return framework_test::run_all();
    }
}
