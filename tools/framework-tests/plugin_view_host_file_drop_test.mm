// File and text drops onto a plug-in editor's view: the editor's view class
// derives from the window host's view, so it takes drops through the same
// NSDraggingDestination methods and view-tree dispatch.
//
// The drags here are SYNTHETIC. A stand-in NSDraggingInfo with a private
// pasteboard is handed straight to the view's destination methods; no drag
// session runs, so this does not show that AppKit delivers a drag from Finder
// or a DAW to an editor inside another application's window.
//
// Every window is borderless and never ordered in.

// timing-stress-exempt: the run loop spin only lets queued frames drain for a bounded span; no check depends on how long anything took.

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/view/drag_drop.hpp>
#include <vellum/view/input_events.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <functional>
#include <memory>
#include <string>

// The two members of NSDraggingInfo the destination methods read.
@interface FrameworkFakeDrag : NSObject
@property (nonatomic, strong) NSPasteboard* draggingPasteboard;
@property (nonatomic, assign) NSPoint draggingLocation;
@end
@implementation FrameworkFakeDrag
@end

namespace {

using namespace vellum::view;
using ViewPoint = vellum::view::Point;
using ViewRect = vellum::view::Rect;

class Zone : public View, public DropReceiver {
public:
    bool accepts = true;
    int accepted = 0, left = 0, dropped = 0;
    ViewPoint drag_at{}, drop_at{}, press_at{};
    DropData last;
    std::function<void()> on_accept_drag;
    std::function<void()> on_accept_drop;
    std::function<void()> on_leave;

    bool accept_drag(const DropData&, ViewPoint local) override {
        drag_at = local;
        const bool claimed = accepts;
        if (claimed) ++accepted;
        if (auto callback = std::move(on_accept_drag)) callback();
        return claimed;
    }
    void leave_drag() override {
        ++left;
        if (auto callback = std::move(on_leave)) callback();
    }
    bool accept_drop(const DropData& data, ViewPoint local) override {
        if (!accepts) return false;
        ++dropped;
        drop_at = local;
        last = data;
        // Moved out first: the callback may destroy this zone.
        if (auto callback = std::move(on_accept_drop)) callback();
        return true;
    }
    void on_mouse_event(const MouseEvent& event) override {
        if (event.is_down) press_at = event.position;
    }
};

class Canvas200 : public View {
public:
    void paint(vellum::canvas::Canvas&) override { ++paints; }
    int paints = 0;
};

void run_main_loop_for(double seconds) {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while ([end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

// A 400x300 CPU editor attached to a hidden window, with one zone at
// {200, 100, 100, 100} unless a test moves it.
struct Editor {
    std::unique_ptr<Canvas200> root = std::make_unique<Canvas200>();
    std::unique_ptr<PluginViewHost> host;
    Zone* zone = nullptr;
    NSWindow* window = nil;
    NSView* view = nil;

    explicit Editor(ViewRect zone_box = {200, 100, 100, 100}) {
        PluginViewHost::Options options;
        options.size = {400, 300};
        options.use_gpu = false;
        host = PluginViewHost::create(*root, options);
        if (!host) return;
        root->set_bounds({0, 0, 400, 300});
        auto owned = std::make_unique<Zone>();
        zone = owned.get();
        root->add_child(std::move(owned));
        framework_test::place(*zone, zone_box);
        window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 400, 300)
                                             styleMask:NSWindowStyleMaskBorderless
                                               backing:NSBackingStoreBuffered
                                                 defer:NO];
        window.releasedWhenClosed = NO;
        view = (__bridge NSView*)host->native_handle();
        host->attach_to_parent((__bridge void*)window.contentView);
    }

    // The editor closes: the host goes first, then the tree it painted.
    void close() {
        host.reset();
        root.reset();
        zone = nullptr;
    }

    ~Editor() {
        close();
        [window close];
    }

    NSPoint window_point(CGFloat x, CGFloat y_from_top) const {
        return [view convertPoint:NSMakePoint(x, view.bounds.size.height - y_from_top)
                           toView:nil];
    }
};

FrameworkFakeDrag* files_at(const Editor& editor, CGFloat x, CGFloat y_from_top) {
    FrameworkFakeDrag* drag = [FrameworkFakeDrag new];
    drag.draggingPasteboard = [NSPasteboard pasteboardWithUniqueName];
    [drag.draggingPasteboard clearContents];
    [drag.draggingPasteboard writeObjects:@[ [NSURL fileURLWithPath:@"/tmp/kick.wav"] ]];
    drag.draggingLocation = editor.window_point(x, y_from_top);
    return drag;
}

NSDragOperation enter(NSView* view, FrameworkFakeDrag* drag) {
    return [(id<NSDraggingDestination>)view draggingEntered:(id<NSDraggingInfo>)drag];
}
NSDragOperation update(NSView* view, FrameworkFakeDrag* drag) {
    return [(id<NSDraggingDestination>)view draggingUpdated:(id<NSDraggingInfo>)drag];
}
void leave(NSView* view, FrameworkFakeDrag* drag) {
    [(id<NSDraggingDestination>)view draggingExited:(id<NSDraggingInfo>)drag];
}
BOOL perform(NSView* view, FrameworkFakeDrag* drag) {
    return [(id<NSDraggingDestination>)view performDragOperation:(id<NSDraggingInfo>)drag];
}

FRAMEWORK_TEST(the_editor_view_registers_for_files_and_text_once_in_a_window) {
    Editor editor;
    CHECK(editor.host != nullptr);
    if (!editor.host) return;
    CHECK([editor.view.registeredDraggedTypes containsObject:NSPasteboardTypeFileURL]);
    CHECK([editor.view.registeredDraggedTypes containsObject:NSPasteboardTypeString]);
}

FRAMEWORK_TEST(a_receiver_accepts_and_nothing_else_returns_no_operation) {
    Editor editor;
    FrameworkFakeDrag* over = files_at(editor, 250, 150);
    CHECK(enter(editor.view, over) == NSDragOperationCopy);
    CHECK(update(editor.view, over) == NSDragOperationCopy);
    CHECK(perform(editor.view, over) == YES);
    CHECK(editor.zone->dropped == 1);
    CHECK(editor.zone->last.type == DropData::Type::files);
    CHECK(editor.zone->last.file_paths.size() == 1);

    // Outside the zone, and over a zone that declines.
    FrameworkFakeDrag* outside = files_at(editor, 20, 20);
    CHECK(enter(editor.view, outside) == NSDragOperationNone);
    CHECK(perform(editor.view, outside) == NO);
    editor.zone->accepts = false;
    CHECK(enter(editor.view, over) == NSDragOperationNone);
    CHECK(perform(editor.view, over) == NO);
    CHECK(editor.zone->dropped == 1);
}

FRAMEWORK_TEST(text_drops_reach_a_receiver) {
    Editor editor;
    FrameworkFakeDrag* drag = files_at(editor, 250, 150);
    [drag.draggingPasteboard clearContents];
    [drag.draggingPasteboard setString:@"cutoff 0.5" forType:NSPasteboardTypeString];
    CHECK(enter(editor.view, drag) == NSDragOperationCopy);
    CHECK(perform(editor.view, drag) == YES);
    CHECK(editor.zone->last.type == DropData::Type::text);
    CHECK(editor.zone->last.text == "cutoff 0.5");
}

void check_drop_matches_press(Editor& editor, CGFloat x, CGFloat y, ViewPoint expected) {
    NSEvent* down = [NSEvent mouseEventWithType:NSEventTypeLeftMouseDown
                                       location:editor.window_point(x, y)
                                  modifierFlags:0
                                      timestamp:0
                                   windowNumber:editor.window.windowNumber
                                        context:nil
                                    eventNumber:0
                                     clickCount:1
                                       pressure:1];
    [editor.view mouseDown:down];
    FrameworkFakeDrag* drag = files_at(editor, x, y);
    CHECK(enter(editor.view, drag) == NSDragOperationCopy);
    CHECK(perform(editor.view, drag) == YES);
    CHECK(editor.zone->press_at.x == expected.x);
    CHECK(editor.zone->press_at.y == expected.y);
    CHECK(editor.zone->drag_at.x == expected.x);
    CHECK(editor.zone->drag_at.y == expected.y);
    CHECK(editor.zone->drop_at.x == expected.x);
    CHECK(editor.zone->drop_at.y == expected.y);
}

FRAMEWORK_TEST(drop_coordinates_match_a_press_at_one_to_one) {
    Editor editor;
    check_drop_matches_press(editor, 220, 130, {20, 30});
}

FRAMEWORK_TEST(drop_coordinates_match_a_press_under_a_scaled_design_viewport) {
    // A 200x100 design in a 400x300 editor: scale 2, 50 points of letterbox
    // above. The zone is at design {100, 25, 50, 50}.
    Editor editor({100, 25, 50, 50});
    editor.host->set_design_viewport(200, 100);
    check_drop_matches_press(editor, 220, 130, {10, 15});
    // The same window point the unscaled zone would cover is outside now.
    CHECK(enter(editor.view, files_at(editor, 320, 220)) == NSDragOperationNone);
}

FRAMEWORK_TEST(exit_clears_the_hover) {
    Editor editor;
    FrameworkFakeDrag* drag = files_at(editor, 250, 150);
    enter(editor.view, drag);
    CHECK(editor.zone->left == 0);
    leave(editor.view, drag);
    CHECK(editor.zone->left == 1);
}

FRAMEWORK_TEST(hover_changes_repaint_and_a_still_hover_does_not) {
    Editor editor;
    run_main_loop_for(0.3);
    FrameworkFakeDrag* drag = files_at(editor, 250, 150);
    int before = editor.root->paints;
    enter(editor.view, drag);
    run_main_loop_for(0.3);
    CHECK(editor.root->paints > before);

    before = editor.root->paints;
    for (int i = 0; i < 20; ++i) update(editor.view, drag);
    run_main_loop_for(0.3);
    CHECK(editor.root->paints == before);

    leave(editor.view, drag);
    run_main_loop_for(0.3);
    CHECK(editor.root->paints > before);

    // A committed drop repaints too: the handler changed what is shown.
    enter(editor.view, drag);
    run_main_loop_for(0.3);
    before = editor.root->paints;
    perform(editor.view, drag);
    run_main_loop_for(0.3);
    CHECK(editor.root->paints > before);
}

FRAMEWORK_TEST(detaching_during_hover_leaves_the_receiver) {
    Editor editor;
    enter(editor.view, files_at(editor, 250, 150));
    editor.host->detach();
    CHECK(editor.zone->left == 1);
}

FRAMEWORK_TEST(closing_during_hover_leaves_the_receiver_once) {
    Editor editor;
    enter(editor.view, files_at(editor, 250, 150));
    // The tree outlives the host, as when a plug-in keeps it between opens.
    editor.host.reset();
    CHECK(editor.zone->left == 1);
}

FRAMEWORK_TEST(a_drop_handler_may_close_the_editor) {
    Editor editor;
    bool closed = false;
    editor.zone->on_accept_drop = [&] { editor.close(); closed = true; };
    NSView* view = editor.view;
    FrameworkFakeDrag* drag = files_at(editor, 250, 150);
    enter(view, drag);
    CHECK(perform(view, drag) == YES);
    CHECK(closed);
    // AppKit may still call the destination it holds.
    CHECK(update(view, drag) == NSDragOperationNone);
    leave(view, drag);
    CHECK(perform(view, drag) == NO);
}

FRAMEWORK_TEST(an_on_drop_function_may_close_the_editor) {
    Editor editor;
    editor.zone->accepts = false;
    bool closed = false;
    editor.zone->on_drop = [&](const std::string&, const std::string&, float, float) {
        editor.close();
        closed = true;
    };
    NSView* view = editor.view;
    FrameworkFakeDrag* drag = files_at(editor, 250, 150);
    CHECK(enter(view, drag) == NSDragOperationCopy);
    CHECK(perform(view, drag) == YES);
    CHECK(closed);
}

// The destination methods keep their own reference to the view, so these cases
// hold none while the editor closes under a call.
FRAMEWORK_TEST(a_hover_callback_may_close_the_editor) {
    std::unique_ptr<Editor> editor;
    __unsafe_unretained NSView* view = nil;
    FrameworkFakeDrag* drag = nil;
    @autoreleasepool {
        editor = std::make_unique<Editor>();
        drag = files_at(*editor, 250, 150);
        view = editor->view;
    }
    bool closed = false;
    editor->zone->on_accept_drag = [&] {
        @autoreleasepool {
            editor->view = nil;
            editor->host.reset();
        }
        closed = true;
    };
    enter(view, drag);
    CHECK(closed);
    CHECK(editor->zone->left >= 1);
}

FRAMEWORK_TEST(a_drop_handler_may_release_the_last_view_reference) {
    std::unique_ptr<Editor> editor;
    __unsafe_unretained NSView* view = nil;
    FrameworkFakeDrag* drag = nil;
    @autoreleasepool {
        editor = std::make_unique<Editor>();
        drag = files_at(*editor, 250, 150);
        view = editor->view;
        enter(view, drag);
    }
    editor->zone->on_accept_drop = [&] {
        @autoreleasepool {
            editor->view = nil;
            editor->close();
        }
    };
    CHECK(perform(view, drag) == YES);
}

// Moving the editor to another parent ends the drag, and the receiver that is
// left behind may close the editor from there.
FRAMEWORK_TEST(leaving_a_receiver_on_reparent_may_close_the_editor) {
    Editor editor;
    NSView* other = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 400, 300)];
    enter(editor.view, files_at(editor, 250, 150));
    bool closed = false;
    editor.zone->on_leave = [&] {
        editor.host.reset();
        closed = true;
    };
    editor.host->attach_to_parent((__bridge void*)other);
    CHECK(closed);
    CHECK(other.subviews.count == 0);
}

FRAMEWORK_TEST(leaving_a_receiver_on_detach_may_close_the_editor) {
    Editor editor;
    enter(editor.view, files_at(editor, 250, 150));
    bool closed = false;
    editor.zone->on_leave = [&] {
        editor.host.reset();
        closed = true;
    };
    editor.host->detach();
    CHECK(closed);
}

// A View::on_drop function runs once per file; closing the editor ends that.
FRAMEWORK_TEST(files_after_the_one_that_closed_the_editor_are_not_delivered) {
    Editor editor;
    editor.zone->accepts = false;
    int calls = 0;
    editor.zone->on_drop = [&](const std::string&, const std::string&, float, float) {
        ++calls;
        editor.close();
    };
    NSView* view = editor.view;
    FrameworkFakeDrag* drag = files_at(editor, 250, 150);
    [drag.draggingPasteboard clearContents];
    [drag.draggingPasteboard writeObjects:@[
        [NSURL fileURLWithPath:@"/tmp/kick.wav"], [NSURL fileURLWithPath:@"/tmp/snare.wav"]
    ]];
    CHECK(enter(view, drag) == NSDragOperationCopy);
    CHECK(perform(view, drag) == YES);
    CHECK(calls == 1);
}

FRAMEWORK_TEST(two_editors_keep_their_own_hover) {
    Editor first;
    Editor second;
    FrameworkFakeDrag* over_first = files_at(first, 250, 150);
    FrameworkFakeDrag* over_second = files_at(second, 250, 150);
    enter(first.view, over_first);
    enter(second.view, over_second);
    leave(first.view, over_first);
    CHECK(first.zone->left == 1);
    CHECK(second.zone->left == 0);
    first.close();
    CHECK(second.zone->left == 0);
    CHECK(perform(second.view, over_second) == YES);
    CHECK(second.zone->dropped == 1);
    CHECK(second.zone->left == 1);
}

} // namespace

int main() {
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all();
    }
}
