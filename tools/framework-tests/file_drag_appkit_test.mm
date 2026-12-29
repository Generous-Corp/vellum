// Which calls reach AppKit's drag session, on both macOS drag-out paths: the
// platform's begin_file_drag and the view layer's. The view handed in records
// the session instead of starting one, so no drag appears on screen, and the
// test reports each session's end itself. The held mouse button and the event
// being handled are what AppKit would say, set by the test.

#include "framework_test.hpp"

#include <vellum/platform/file_drag.hpp>
#include <vellum/platform/main_thread.hpp>
#include <vellum/view/drag_drop.hpp>
#include <vellum/view/view_lifecycle.hpp>

#import <Cocoa/Cocoa.h>
#include <objc/runtime.h>

#include "pulp_mac_objc_names.h"
#include "window_host_mac_view.h"

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>
#include <unistd.h>

// What the view drag file needs from the rest of the view layer. Its drop
// handling is not under test.
@implementation VellumMirrorView
@end

namespace vellum::view {
EditorCallScope::EditorCallScope() noexcept {}
EditorCallScope::~EditorCallScope() {}
bool dispatch_drop(View&, DragSession&, const DropData&, Point) { return false; }
bool dispatch_drag_enter(View&, DragSession&, const DropData&, Point) { return false; }
void dispatch_drag_exit(View&, DragSession&) {}
}  // namespace vellum::view

static NSUInteger g_buttons = 1;
static NSEvent* g_event = nil;

@interface RecordingView : NSView
@property(nonatomic) int sessions;
@property(nonatomic, strong) id source;
@property(nonatomic) BOOL refuses;
@end

@implementation RecordingView
- (NSDraggingSession*)beginDraggingSessionWithItems:(NSArray<NSDraggingItem*>*)items
                                              event:(NSEvent*)event
                                             source:(id<NSDraggingSource>)source {
    if (self.refuses) return nil;
    self.sessions += 1;
    self.source = source;
    return (NSDraggingSession*)@"a session";
}
@end

namespace {

using namespace std::chrono_literals;
namespace vp = vellum::platform;

NSUInteger pressed_buttons(id, SEL) { return g_buttons; }
NSEvent* current_event(id, SEL) { return g_event; }

struct Stage {
    NSWindow* window;
    RecordingView* view;
    std::string file;
    vp::MainThreadScope scope;

    Stage() {
        [NSApplication sharedApplication];
        method_setImplementation(class_getClassMethod(NSEvent.class, @selector(pressedMouseButtons)),
                                 reinterpret_cast<IMP>(&pressed_buttons));
        method_setImplementation(
            class_getInstanceMethod(NSApplication.class, @selector(currentEvent)),
            reinterpret_cast<IMP>(&current_event));
        window = [[NSWindow alloc] initWithContentRect:NSMakeRect(-20000, -20000, 200, 100)
                                             styleMask:NSWindowStyleMaskBorderless
                                               backing:NSBackingStoreBuffered
                                                 defer:NO];
        view = [[RecordingView alloc] initWithFrame:NSMakeRect(0, 0, 200, 100)];
        [window.contentView addSubview:view];
        char name[] = "/tmp/vellum-file-drag-appkit-XXXXXX";
        const int fd = ::mkstemp(name);
        if (fd >= 0) ::close(fd);
        file = name;
        press(NSEventTypeLeftMouseDragged);
    }
    ~Stage() { std::remove(file.c_str()); }

    // The mouse event being handled; `age` seconds old, as in a slow gesture.
    void press(NSEventType type, double age = 0) {
        g_event = [NSEvent mouseEventWithType:type
                                     location:NSMakePoint(50, 50)
                                modifierFlags:0
                                    timestamp:NSProcessInfo.processInfo.systemUptime - age
                                 windowNumber:window.windowNumber
                                      context:nil
                                  eventNumber:1
                                   clickCount:1
                                     pressure:1];
    }
    bool drag_platform() {
        vp::FileDragRequest request;
        request.paths = {file};
        return vp::begin_file_drag(scope, (__bridge void*)view, request, {}) ==
               vp::FileDragError::none;
    }
    bool drag_view() {
        vellum::view::FileDragRequest request;
        request.file_paths = {file};
        return vellum::view::begin_file_drag((__bridge void*)view, request);
    }
    // What AppKit tells the source while its session moves, and when it is over.
    void move(id source) {
        [(id<NSDraggingSource>)source draggingSession:(NSDraggingSession* _Nonnull)nil
                                         movedToPoint:NSZeroPoint];
    }
    void end(NSDragOperation operation) {
        [(id<NSDraggingSource>)view.source draggingSession:(NSDraggingSession* _Nonnull)nil
                                             endedAtPoint:NSZeroPoint
                                                operation:operation];
        view.source = nil;
    }
};

Stage& stage() {
    static Stage* s = new Stage;
    return *s;
}

void both_paths(void (*check)(Stage&, bool (Stage::*)())) {
    @autoreleasepool {
        g_buttons = 1;
        stage().press(NSEventTypeLeftMouseDragged);
        check(stage(), &Stage::drag_platform);
        check(stage(), &Stage::drag_view);
    }
}

FRAMEWORK_TEST(a_normal_drag_and_a_slow_one_start) {
    CHECK(stage().window.windowNumber > 0); // the events below name this window
    both_paths([](Stage& s, bool (Stage::*drag)()) {
        const int before = s.view.sessions;
        CHECK((s.*drag)());
        s.end(NSDragOperationCopy);
        // Held for seconds before it moved: the event is old, the button down.
        s.press(NSEventTypeLeftMouseDragged, 30.0);
        CHECK((s.*drag)());
        s.end(NSDragOperationCopy);
        CHECK(s.view.sessions == before + 2);
    });
}

FRAMEWORK_TEST(a_drag_straight_after_a_cancelled_one_starts) {
    both_paths([](Stage& s, bool (Stage::*drag)()) {
        CHECK((s.*drag)());
        s.end(NSDragOperationNone);
        CHECK((s.*drag)());
        s.end(NSDragOperationNone);
    });
}

FRAMEWORK_TEST(a_button_already_up_starts_nothing_and_blocks_nothing) {
    both_paths([](Stage& s, bool (Stage::*drag)()) {
        const int before = s.view.sessions;
        g_buttons = 0;
        CHECK(!(s.*drag)());
        CHECK(s.view.sessions == before);
        g_buttons = 1;
        CHECK((s.*drag)());
        s.end(NSDragOperationCopy);
    });
}

FRAMEWORK_TEST(no_second_drag_on_either_path_while_one_is_ending) {
    both_paths([](Stage& s, bool (Stage::*drag)()) {
        CHECK((s.*drag)());
        const int started = s.view.sessions;
        id first = s.view.source;
        CHECK(!s.drag_platform());
        CHECK(!s.drag_view());
        CHECK(s.view.sessions == started);
        s.view.source = first;
        s.end(NSDragOperationCopy);
    });
}

FRAMEWORK_TEST(the_button_that_must_be_held_is_the_events_own) {
    both_paths([](Stage& s, bool (Stage::*drag)()) {
        g_buttons = 1u << 1; // only the right button, for a left drag
        CHECK(!(s.*drag)());
        s.press(NSEventTypeRightMouseDragged);
        CHECK((s.*drag)());
        s.end(NSDragOperationCopy);
        s.press(NSEventTypeLeftMouseDragged);
        g_buttons = 1;
    });
}

FRAMEWORK_TEST(a_session_appkit_does_not_start_blocks_nothing) {
    both_paths([](Stage& s, bool (Stage::*drag)()) {
        s.view.refuses = YES;
        CHECK(!(s.*drag)());
        s.view.refuses = NO;
        CHECK((s.*drag)());
        s.end(NSDragOperationCopy);
    });
}

// A drag held for longer than the expiry keeps blocking while it moves; one
// whose end never arrives stops blocking, and its late end frees nothing.
FRAMEWORK_TEST(a_drag_whose_end_never_arrives_blocks_only_for_a_while) {
    @autoreleasepool {
        g_buttons = 1;
        Stage& s = stage();
        s.press(NSEventTypeLeftMouseDragged);
        CHECK(s.drag_platform());
        id first = s.view.source;
        std::this_thread::sleep_for(vp::detail::system_drag_expiry - 4s);
        s.move(first);
        std::this_thread::sleep_for(5s); // past the expiry, counted from the start
        CHECK(!s.drag_view());
        std::this_thread::sleep_for(vp::detail::system_drag_expiry - 5s + 100ms);
        CHECK(s.drag_view());
        id second = s.view.source;
        s.view.source = first;
        s.end(NSDragOperationNone); // the first one's end, late
        CHECK(!s.drag_platform());
        // The view path's own movement reports keep its drag guarded too.
        std::this_thread::sleep_for(vp::detail::system_drag_expiry - 4s);
        s.move(second);
        std::this_thread::sleep_for(5s);
        CHECK(!s.drag_platform());
        s.view.source = second;
        s.end(NSDragOperationCopy);
        CHECK(s.drag_platform());
        s.end(NSDragOperationCopy);
    }
}

}  // namespace

int main() {
    return framework_test::run_all();
}
