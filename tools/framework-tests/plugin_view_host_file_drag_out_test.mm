// Dragging a file out of a plug-in editor, on both macOS paths: the platform's
// begin_file_drag and the view layer's start_file_drag. Mouse events are handed
// straight to the host view. AppKit's drag session is replaced, so nothing is
// dragged on screen: the test records what each session would carry and reports
// its end itself, or leaves it unreported.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/platform/file_drag.hpp>
#include <vellum/platform/main_thread.hpp>
#include <vellum/view/drag_drop.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <objc/runtime.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

using namespace std::chrono_literals;
using namespace vellum::view;
namespace vp = vellum::platform;

struct Session {
    std::string file;
    id source;
};
std::vector<Session> g_sessions;
bool g_appkit_refuses = false;
NSEvent* g_event = nil;
NSUInteger g_buttons = 0; // what +[NSEvent pressedMouseButtons] answers

}  // namespace

// Stands in for the session AppKit returns: only what the drag code sets.
@interface FileDragOutTestSession : NSObject
@property(nonatomic) BOOL animatesToStartingPositionsOnCancelOrFail;
@end
@implementation FileDragOutTestSession
- (instancetype)init {
    if ((self = [super init])) _animatesToStartingPositionsOnCancelOrFail = YES;
    return self;
}
@end

namespace {
NSMutableArray<FileDragOutTestSession*>* g_returned = nil;
__weak id g_item = nil; // the last session's dragged item

NSDraggingSession* record_session(id, SEL, NSArray<NSDraggingItem*>* items, NSEvent*,
                                  id<NSDraggingSource> source) {
    if (g_appkit_refuses) return nil;
    NSURL* url = static_cast<NSURL*>(items.firstObject.item);
    g_sessions.push_back({url.path.UTF8String, source});
    FileDragOutTestSession* session = [FileDragOutTestSession new];
    if (g_returned == nil) g_returned = [NSMutableArray array];
    g_item = items.firstObject;
    [g_returned addObject:session];
    return (NSDraggingSession*)session;
}
NSEvent* current_event(id, SEL) { return g_event; }
NSUInteger pressed_buttons(id, SEL) { return g_buttons; }

std::string temporary_file() {
    char name[] = "/tmp/vellum-file-drag-out-XXXXXX";
    const int fd = ::mkstemp(name);
    if (fd >= 0) ::close(fd);
    return name;
}

/// A row that drags its own file out, by one path or the other.
class Row : public View {
public:
    std::string file = temporary_file();
    NSView* host_view = nil;
    vp::MainThreadScope* scope = nullptr;
    bool by_view_path = false;
    bool immediate = true;
    int attempts = 0;
    bool started = false;
    int ends = 0;

    ~Row() override { std::remove(file.c_str()); }
    bool wants_mouse_input() const override { return true; }
    bool wants_immediate_drag() const override { return immediate; }
    void on_mouse_drag(vellum::view::Point) override {
        if (attempts++ > 0) return;
        if (by_view_path) {
            FileDragRequest request;
            request.file_paths = {file};
            started = start_file_drag(request);
        } else {
            vp::FileDragRequest request;
            request.paths = {file};
            started = vp::begin_file_drag(*scope, (__bridge void*)host_view, request,
                                          [this](vp::FileDragEnd) { ++ends; }) ==
                      vp::FileDragError::none;
        }
    }
};

struct Editor {
    View root;
    Row* first = nullptr;
    Row* second = nullptr;
    std::unique_ptr<PluginViewHost> host;
    NSView* view = nil;
    NSWindow* window = nil;
    vp::MainThreadScope scope;
    NSInteger press = 0; // the eventNumber one press's events share

    explicit Editor(bool by_view_path) {
        [NSApplication sharedApplication];
        static const bool replaced = [] {
            method_setImplementation(
                class_getInstanceMethod(NSView.class,
                                        @selector(beginDraggingSessionWithItems:event:source:)),
                reinterpret_cast<IMP>(&record_session));
            method_setImplementation(
                class_getInstanceMethod(NSApplication.class, @selector(currentEvent)),
                reinterpret_cast<IMP>(&current_event));
            method_setImplementation(
                class_getClassMethod(NSEvent.class, @selector(pressedMouseButtons)),
                reinterpret_cast<IMP>(&pressed_buttons));
            return true;
        }();
        (void)replaced;
        g_sessions.clear();
        [g_returned removeAllObjects];
        g_appkit_refuses = false;
        auto a = std::make_unique<Row>();
        auto b = std::make_unique<Row>();
        first = a.get();
        second = b.get();
        root.add_child(std::move(a));
        root.add_child(std::move(b));
        PluginViewHost::Options options;
        options.size = {200, 100};
        host = PluginViewHost::create(root, options);
        if (!host) return;
        root.set_bounds({0, 0, 200, 100});
        framework_test::place(*first, {0, 0, 200, 50});
        framework_test::place(*second, {0, 50, 200, 50});
        view = (__bridge NSView*)host->native_handle();
        window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 200, 100)
                                             styleMask:NSWindowStyleMaskBorderless
                                               backing:NSBackingStoreBuffered
                                                 defer:NO]; // events name its number
        window.releasedWhenClosed = NO;
        window.contentView = view;
        CHECK(window.windowNumber > 0);
        // As on screen with a display link: drag motion waits for the frame.
        [view setValue:@YES forKey:@"coalescePointerInput"];
        for (Row* row : {first, second}) {
            row->host_view = view;
            row->scope = &scope;
            row->by_view_path = by_view_path;
        }
    }
    ~Editor() {
        if (window) window.contentView = [[NSView alloc] initWithFrame:NSZeroRect];
        root.set_plugin_view_host(nullptr);
        host.reset();
        g_event = nil;
    }

    void send(NSEventType type, CGFloat x, CGFloat y_from_top) {
        const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
        g_event = [NSEvent mouseEventWithType:type
                                     location:[view convertPoint:in_view toView:nil]
                                modifierFlags:0
                                    timestamp:NSProcessInfo.processInfo.systemUptime
                                 windowNumber:window.windowNumber
                                      context:nil
                                  eventNumber:type == NSEventTypeLeftMouseDown ? ++press : press
                                   clickCount:1
                                     pressure:1];
        g_buttons = type == NSEventTypeLeftMouseUp ? 0 : 1;
        if (type == NSEventTypeLeftMouseDown) [view mouseDown:g_event];
        else if (type == NSEventTypeLeftMouseDragged) [view mouseDragged:g_event];
        else [view mouseUp:g_event];
    }
    void press_and_move(Row& row) {
        const CGFloat y = &row == first ? 25 : 75;
        row.attempts = 0;
        row.started = false;
        send(NSEventTypeLeftMouseDown, 50, y);
        send(NSEventTypeLeftMouseDragged, 70, y);
    }
    void release(Row& row) { send(NSEventTypeLeftMouseUp, 70, &row == first ? 25 : 75); }
    void frame() { [view performSelector:@selector(flushCoalescedPointerInput)]; }
};

// Lets delayed main-queue work run.
void run_main_loop(double seconds) { CFRunLoopRunInMode(kCFRunLoopDefaultMode, seconds, false); }

// What AppKit tells a session's source while it moves, and when it is over.
void move(id source) {
    [(id<NSDraggingSource>)source draggingSession:(NSDraggingSession* _Nonnull)nil
                                     movedToPoint:NSZeroPoint];
}
void end_now(id source, NSDragOperation operation = NSDragOperationCopy) {
    [(id<NSDraggingSource>)source draggingSession:(NSDraggingSession* _Nonnull)nil
                                     endedAtPoint:NSZeroPoint
                                        operation:operation];
}
void end(id source, NSDragOperation operation = NSDragOperationCopy) { end_now(source, operation); }

void both_paths(void (*check)(Editor&)) {
    for (bool by_view_path : {false, true}) {
        @autoreleasepool {
            Editor editor(by_view_path);
            CHECK(editor.host != nullptr);
            if (editor.host) check(editor);
        }
    }
}

FRAMEWORK_TEST(the_drag_starts_while_the_mouse_drag_event_is_handled) {
    both_paths([](Editor& e) {
        e.press_and_move(*e.first);
        // No frame has passed and the button has not come up.
        CHECK(e.first->started);
        CHECK(g_sessions.size() == 1);
        // A refused drop still slides back, as AppKit does by default.
        CHECK(g_returned.count == 1 &&
              g_returned.firstObject.animatesToStartingPositionsOnCancelOrFail);
        if (!g_sessions.empty()) end(g_sessions.back().source);
    });
}

/// Shortens how long a drag's objects are held, for one test.
struct ShortHold {
    vp::detail::DragHoldTimes before = vp::detail::drag_hold_times();
    ShortHold() { vp::detail::drag_hold_times() = {400ms, 1500ms}; }
    ~ShortHold() { vp::detail::drag_hold_times() = before; }
};

/// What one drag left behind, without keeping any of it alive.
struct Left {
    __weak id source = nil;
    __weak id session = nil;
    __weak id item = nil;
};

Left drag_and_forget(Editor& e, bool reports_its_end) {
    Left left;
    @autoreleasepool {
        e.press_and_move(*e.first);
        if (g_sessions.empty() || g_returned.count == 0) return left;
        left.source = g_sessions.back().source;
        left.session = g_returned.lastObject;
        left.item = g_item;
        if (reports_its_end) end(left.source);
        g_sessions.clear();
        [g_returned removeAllObjects];
    }
    return left;
}

FRAMEWORK_TEST(what_the_system_may_still_message_outlives_the_end_and_then_goes) {
    const ShortHold hold;
    both_paths([](Editor& e) {
        const Left left = drag_and_forget(e, true);
        @autoreleasepool {
            CHECK(left.source != nil);
            CHECK(left.session != nil);
            CHECK(left.item != nil);
        }
        @autoreleasepool { run_main_loop(0.8); }
        CHECK(left.source == nil);
        CHECK(left.session == nil);
        CHECK(left.item == nil);
    });
}

FRAMEWORK_TEST(a_drag_that_never_ends_lets_go_at_the_limit) {
    const ShortHold hold;
    both_paths([](Editor& e) {
        const Left left = drag_and_forget(e, false);
        @autoreleasepool { run_main_loop(0.6); } // past the linger, not the limit
        CHECK(left.session != nil);
        @autoreleasepool { run_main_loop(1.4); }
        CHECK(left.session == nil);
        CHECK(left.item == nil);
        // The source itself stays: the system may yet report to it.
        CHECK(left.source != nil);
        @autoreleasepool { if (id source = left.source) end(source); }
        @autoreleasepool { run_main_loop(0.8); }
        CHECK(left.source == nil);
    });
}

// Run under Guard Malloc to make a late use of anything freed fault.
FRAMEWORK_TEST(closing_the_editor_right_after_a_drag_is_safe_past_the_release) {
    for (bool by_view_path : {false, true}) {
        @autoreleasepool {
            Left left;
            @autoreleasepool {
                Editor editor(by_view_path);
                CHECK(editor.host != nullptr);
                if (!editor.host) continue;
                left = drag_and_forget(editor, true);
            } // the window closes and the plug-in's editor is destroyed
            @autoreleasepool { run_main_loop(10.0); }
            CHECK(left.source == nil);
            CHECK(left.session == nil);
        }
    }
}

FRAMEWORK_TEST(no_drag_starts_once_the_button_is_up) {
    both_paths([](Editor& e) {
        e.first->immediate = false; // motion waits for the frame
        e.press_and_move(*e.first);
        g_buttons = 0; // released; the release event is still queued
        e.frame();
        CHECK(e.first->started); // accepted, and reported as dropped nowhere
        CHECK(g_sessions.empty());
        run_main_loop(0.1);
        if (!e.first->by_view_path) CHECK(e.first->ends == 1);
    });
}

// With left and right swapped, the button reported down may not be the one the
// event names.
FRAMEWORK_TEST(a_drag_starts_while_any_button_is_still_down) {
    both_paths([](Editor& e) {
        e.first->immediate = false; // motion waits for the frame
        e.press_and_move(*e.first); // a left drag
        g_buttons = 2;              // only the right button reads as down
        e.frame();
        CHECK(e.first->started);
        CHECK(g_sessions.size() == 1);
        if (!g_sessions.empty()) end(g_sessions.back().source);
    });
}

FRAMEWORK_TEST(held_motion_delivered_after_the_release_starts_nothing) {
    both_paths([](Editor& e) {
        e.first->immediate = false;
        e.press_and_move(*e.first);
        CHECK(e.first->attempts == 0); // held for the frame
        e.release(*e.first);           // which delivers it first
        CHECK(e.first->attempts == 1);
        CHECK(!e.first->started);
        CHECK(g_sessions.empty());
    });
}

FRAMEWORK_TEST(two_quick_drags_each_carry_their_own_rows_file) {
    both_paths([](Editor& e) {
        e.press_and_move(*e.first);
        e.release(*e.first);
        CHECK(g_sessions.size() == 1);
        if (g_sessions.size() == 1) end(g_sessions[0].source, NSDragOperationNone);
        // At once, with no frame in between.
        e.press_and_move(*e.second);
        e.frame();
        CHECK(g_sessions.size() == 2);
        if (g_sessions.size() == 2) {
            CHECK(g_sessions[0].file == e.first->file);
            CHECK(g_sessions[1].file == e.second->file);
            end(g_sessions[1].source);
        }
    });
}

// A refusal is reported like a drag dropped nowhere, after the call, and leaves
// the open drag alone: its own end still arrives, once.
FRAMEWORK_TEST(no_second_drag_while_one_is_open_and_the_next_press_works) {
    both_paths([](Editor& e) {
        e.press_and_move(*e.first);
        e.release(*e.first);
        e.press_and_move(*e.second);
        CHECK(e.second->started); // accepted
        CHECK(e.second->ends == 0); // nothing from inside the call
        CHECK(g_sessions.size() == 1);
        e.release(*e.second);
        run_main_loop(0.1);
        if (!e.second->by_view_path) CHECK(e.second->ends == 1);
        CHECK(e.first->ends == 0); // still open
        if (g_sessions.empty()) return;
        end(g_sessions[0].source);
        run_main_loop(0.1);
        if (!e.first->by_view_path) CHECK(e.first->ends == 1);
        if (!e.second->by_view_path) CHECK(e.second->ends == 1);
        e.press_and_move(*e.second);
        CHECK(g_sessions.size() == 2);
        if (g_sessions.size() == 2) end(g_sessions[1].source);
    });
}

// Two plug-in windows share the one system drag. The window that is refused is
// told, so it does not go on treating the drag as its own and turning drops away.
FRAMEWORK_TEST(a_window_refused_for_anothers_drag_is_told_and_the_other_is_not) {
    @autoreleasepool {
        Editor a(false);
        Editor b(false);
        CHECK(a.host != nullptr && b.host != nullptr);
        if (!a.host || !b.host) return;
        a.press_and_move(*a.first);
        a.release(*a.first);
        b.press_and_move(*b.first);
        b.release(*b.first);
        run_main_loop(0.1);
        CHECK(g_sessions.size() == 1);
        CHECK(b.first->ends == 1);
        CHECK(a.first->ends == 0);
        if (g_sessions.empty()) return;
        end(g_sessions[0].source);
        run_main_loop(0.1);
        CHECK(a.first->ends == 1);
        CHECK(b.first->ends == 1);
    }
}

FRAMEWORK_TEST(a_session_appkit_does_not_start_blocks_nothing) {
    both_paths([](Editor& e) {
        g_appkit_refuses = true;
        e.press_and_move(*e.first);
        CHECK(!e.first->started);
        e.release(*e.first);
        g_appkit_refuses = false;
        e.press_and_move(*e.first);
        CHECK(e.first->started);
        if (!g_sessions.empty()) end(g_sessions.back().source);
    });
}

FRAMEWORK_TEST(a_drag_held_still_keeps_its_press_and_finishes_when_dropped) {
    both_paths([](Editor& e) {
        e.press_and_move(*e.first);
        CHECK(g_sessions.size() == 1);
        if (g_sessions.size() != 1) return;
        const id held = g_sessions[0].source;
        std::this_thread::sleep_for(10s);
        // The same press asking again starts nothing, and is told so.
        e.first->attempts = 0;
        e.send(NSEventTypeLeftMouseDragged, 71, 25);
        CHECK(e.first->attempts == 1);
        CHECK(g_sessions.size() == 1);
        run_main_loop(0.1);
        if (!e.first->by_view_path) CHECK(e.first->ends == 1); // the refusal
        move(held);
        end(held);
        e.release(*e.first);
        // The platform path reports the end on the next run loop turn.
        [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.1]];
        if (!e.first->by_view_path) CHECK(e.first->ends == 2); // and now the drag's own end
        e.press_and_move(*e.second);
        CHECK(e.second->started);
        if (g_sessions.size() == 2) end(g_sessions[1].source);
    });
}

// macOS does not always report a drag's end. The claim counts from the drag's
// last movement, and a late end from that drag frees nothing of a newer one.
FRAMEWORK_TEST(a_drag_whose_end_never_arrives_blocks_only_for_a_while) {
    both_paths([](Editor& e) {
        e.press_and_move(*e.first);
        e.release(*e.first);
        CHECK(g_sessions.size() == 1);
        if (g_sessions.size() != 1) return;
        const id lost = g_sessions[0].source;
        std::this_thread::sleep_for(vp::detail::system_drag_expiry - 1s);
        move(lost);
        std::this_thread::sleep_for(2s); // past the expiry, counted from the start
        e.press_and_move(*e.second);
        CHECK(g_sessions.size() == 1);
        e.release(*e.second);
        std::this_thread::sleep_for(vp::detail::system_drag_expiry - 2s + 100ms);
        e.press_and_move(*e.second);
        CHECK(g_sessions.size() == 2);
        e.release(*e.second);
        if (g_sessions.size() != 2) return;
        end(lost, NSDragOperationNone);
        e.press_and_move(*e.first);
        CHECK(g_sessions.size() == 2);
        e.release(*e.first);
        // The newer drag's own movement keeps it guarded as well.
        std::this_thread::sleep_for(vp::detail::system_drag_expiry - 1s);
        move(g_sessions[1].source);
        std::this_thread::sleep_for(2s);
        e.press_and_move(*e.first);
        CHECK(g_sessions.size() == 2);
        e.release(*e.first);
        end(g_sessions[1].source);
    });
}

}  // namespace

FRAMEWORK_TEST(a_copy_with_another_mark_layout_never_replaces_the_mark) {
    @autoreleasepool {
        auto* mine = static_cast<unsigned char*>(vellum::platform::detail::shared_drag_storage(8));
        mine[0] = 7;
        void* other = vellum::platform::detail::shared_drag_storage(16);
        CHECK(other != static_cast<void*>(mine));
        CHECK(vellum::platform::detail::shared_drag_storage(8) == static_cast<void*>(mine));
        CHECK(mine[0] == 7);
    }
}

int main() {
    return framework_test::run_all();
}
