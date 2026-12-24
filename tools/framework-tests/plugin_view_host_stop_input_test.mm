// PluginViewHost::stop_input() on the macOS editor host. The window is never
// ordered in; events are handed to the views as AppKit does.

// timing-stress-exempt: the waits only let frames and a 20 ms long press happen; a longer one changes nothing.

#include "stopped_input_scenes.hpp"

#import <AppKit/AppKit.h>

// Stands in for the host application's view, which gets the editor's keys.
@interface StopInputKeySink : NSView
@property(nonatomic) int downs;
@end

@implementation StopInputKeySink
- (BOOL)acceptsFirstResponder { return YES; }
- (void)keyDown:(NSEvent*)event { ++_downs; }
- (void)keyUp:(NSEvent*)event {}
@end

namespace {

using namespace vellum::view;
using namespace framework_test;

void run_frames() {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:0.08];
    while (end.timeIntervalSinceNow > 0)
        @autoreleasepool {
            [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                     beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
        }
}

void open_editor(View& root, const std::function<void(InputDriver&)>& steps) {
    @autoreleasepool {
        PluginViewHost::Options options;
        options.size = {120, 80};
        options.use_gpu = false;
        auto host = PluginViewHost::create(root, options);
        CHECK(host != nullptr);
        if (!host) return;
        NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 120, 80)
                                                       styleMask:NSWindowStyleMaskBorderless
                                                         backing:NSBackingStoreBuffered
                                                           defer:NO];
        window.releasedWhenClosed = NO;
        StopInputKeySink* sink = [[StopInputKeySink alloc] initWithFrame:NSMakeRect(0, 0, 120, 80)];
        window.contentView = sink;
        host->attach_to_parent((__bridge void*)sink);
        NSView* view = (__bridge NSView*)host->native_handle();
        const auto mouse = [&](NSEventType type, float x, float y) {
            return [NSEvent mouseEventWithType:type
                                      location:NSMakePoint(x, 80 - y)
                                 modifierFlags:0
                                     timestamp:NSProcessInfo.processInfo.systemUptime
                                  windowNumber:window.windowNumber
                                       context:nil
                                   eventNumber:0
                                    clickCount:1
                                      pressure:1.0];
        };
        InputDriver driver;
        driver.host = host.get();
        driver.move = [&](float x, float y) {
            [view mouseMoved:mouse(NSEventTypeMouseMoved, x, y)];
        };
        driver.press = [&](float x, float y) {
            [view mouseDown:mouse(NSEventTypeLeftMouseDown, x, y)];
        };
        driver.drag = [&](float x, float y) {
            [view mouseDragged:mouse(NSEventTypeLeftMouseDragged, x, y)];
        };
        driver.release = [&](float x, float y) {
            [view mouseUp:mouse(NSEventTypeLeftMouseUp, x, y)];
        };
        driver.wheel = [&] {
            CGEventRef cg =
                CGEventCreateScrollWheelEvent2(nullptr, kCGScrollEventUnitLine, 1, 1, 0, 0);
            CGEventSetLocation(
                cg, CGPointMake(60, NSScreen.screens.firstObject.frame.size.height - 40));
            [view scrollWheel:[NSEvent eventWithCGEvent:cg]];
            CFRelease(cg);
        };
        driver.key = [&] {
            const auto key = [&](NSEventType type) {
                return [NSEvent keyEventWithType:type
                                        location:NSZeroPoint
                                   modifierFlags:0
                                       timestamp:NSProcessInfo.processInfo.systemUptime
                                    windowNumber:window.windowNumber
                                         context:nil
                                      characters:@"a"
                     charactersIgnoringModifiers:@"a"
                                       isARepeat:NO
                                         keyCode:0];
            };
            NSEvent* down = key(NSEventTypeKeyDown);
            if (![view performKeyEquivalent:down]) [window.firstResponder keyDown:down];
            [window.firstResponder keyUp:key(NSEventTypeKeyUp)];
        };
        driver.keys_handed_on = [&] { return sink.downs; };
        driver.frames = run_frames;
        driver.close = [&] { host.reset(); };
        steps(driver);
        host.reset();
        [window close];
    }
    run_frames();
}

FRAMEWORK_TEST(no_view_in_an_editor_hears_input_after_it_was_stopped) {
    check_stopped_input(open_editor);
}

// The key belongs to the host application even before a frame has given the
// keyboard back to it.
FRAMEWORK_TEST(a_key_goes_to_the_host_application_at_once) {
    int calls = 0;
    InputListener root(calls, InputScene::text_focus);
    root.set_bounds({0, 0, 120, 80});
    open_editor(root, [&](InputDriver& driver) {
        driver.press(60, 40);
        driver.release(60, 40);
        driver.key();
        CHECK(driver.keys_handed_on() == 0);
        const int before = calls;
        CHECK(driver.host->stop_input());
        driver.key();
        CHECK(driver.keys_handed_on() == 1);
        CHECK(calls == before);
    });
}

// A click runs from the main queue, after the release that made it.
FRAMEWORK_TEST(a_click_that_still_waits_is_dropped) {
    for (const bool stop : {true, false}) {
        int clicks = 0;
        View root;
        root.set_bounds({0, 0, 120, 80});
        root.on_click = [&] { ++clicks; };
        open_editor(root, [&](InputDriver& driver) {
            driver.press(60, 40);
            driver.release(60, 40);
            CHECK(clicks == 0);
            if (stop) CHECK(driver.host->stop_input());
            driver.frames();
            CHECK(clicks == (stop ? 0 : 1));
        });
    }
}

} // namespace

int main() {
    @autoreleasepool {
        [NSApplication sharedApplication];
        return run_all();
    }
}
