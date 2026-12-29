#include <vellum/platform/file_drag.hpp>
#include "../../../platform/src/keep_loaded.hpp"
#include <vellum/view/drag_drop.hpp>
#include <vellum/view/view_lifecycle.hpp>

#ifdef __APPLE__
#import <Cocoa/Cocoa.h>

// Per-binary-unique ObjC class names (renames VellumMirrorFileDragSource and the VellumMirrorView
// the drag category attaches to when a shipped binary defines
// PULP_VIEW_OBJC_SUFFIX). Must precede the first reference to those classes.
#include "pulp_mac_objc_names.h"
// The category below extends the standalone host NSView; its interface is
// shared with the file that implements it. The hosted plug-in editor views get
// the same behavior from plugin_view_host_mac_drag.mm.
#include "drag_drop_mac_internal.h"
#include "window_host_mac_view.h"

#include <unordered_map>

// macOS native drag-drop delivery.
//
// Two layers live here, both for the macOS NSView host:
//   1. The legacy register_drop_target / DropTarget registration API (kept for
//      source compatibility; see the note in drag_drop.hpp).
//   2. The real delivery path: an NSDraggingDestination category on VellumMirrorView
//      (the host's content NSView) that extracts the pasteboard payload and
//      routes it into the cross-platform view-tree dispatch core
//      (dispatch_drag_*/dispatch_drop in drag_drop.cpp) — the same core the SDL
//      standalone host uses. VellumMirrorView registers for dragged types in its init
//      (window_host_mac.mm); this file implements what happens when a drag
//      arrives.

// Store active legacy drop targets (DropTarget registration path).
static std::unordered_map<void*, vellum::view::DropTarget*> g_drop_targets;

@interface VellumMirrorView (PulpDragDrop) <NSDraggingDestination>
@end

@implementation VellumMirrorView (PulpDragDrop)

// Register the content view for file + text drags once it joins a window. Done
// here (a category override of NSView's no-op) rather than in VellumMirrorView's init so
// the host file (window_host_mac.mm) needs no change. VellumMirrorView does not define
// this method, so this is the class's sole implementation; VellumMirrorMetalView inherits
// it. Safe to call repeatedly — AppKit treats re-registration idempotently.
- (void)viewDidMoveToWindow {
    [super viewDidMoveToWindow];
    if (self.window) {
        [self registerForDraggedTypes:@[
            NSPasteboardTypeFileURL,
            NSPasteboardTypeString
        ]];
    }
}

// Convert a drag's window-space location into root-view coordinates, mirroring
// VellumMirrorView's -localPoint: (NSView is not flipped → flip Y; then apply the
// inverse design-viewport transform when one is set).
- (vellum::view::Point)pulpDropPoint:(id<NSDraggingInfo>)sender {
    NSPoint p = [self convertPoint:[sender draggingLocation] fromView:nil];
    float viewHeight = static_cast<float>(self.bounds.size.height);
    vellum::view::Point pt{static_cast<float>(p.x), viewHeight - static_cast<float>(p.y)};
    if (self.pointTransform) pt = self.pointTransform(pt);
    return pt;
}

- (NSDragOperation)draggingEntered:(id<NSDraggingInfo>)sender {
    return [self draggingUpdated:sender];
}

// A receiver's callbacks may close the editor, so every method that runs one
// keeps the view alive until it returns. A plug-in editor draws only when asked,
// so a change of hovered receiver asks for a frame; a still hover does not.
- (NSDragOperation)draggingUpdated:(id<NSDraggingInfo>)sender {
    if (!self.rootView) return NSDragOperationNone;
    CFAutorelease(CFRetain((__bridge CFTypeRef)self));
    @autoreleasepool {
        const vellum::view::EditorCallScope call;
        auto session = vellum::view::mac_drag_session((__bridge void*)self);
        auto data = vellum::view::extract_drop_data(sender);
        const auto* hovered = session->hover;
        bool accepted = vellum::view::dispatch_drag_enter(
            *self.rootView, *session, data, [self pulpDropPoint:sender]);
        if (session->hover != hovered) [self setNeedsDisplay:YES];
        return accepted ? NSDragOperationCopy : NSDragOperationNone;
    }
}

- (void)draggingExited:(id<NSDraggingInfo>)sender {
    const vellum::view::EditorCallScope call;
    (void)sender;
    if (!self.rootView) return;
    CFAutorelease(CFRetain((__bridge CFTypeRef)self));
    auto session = vellum::view::mac_drag_session((__bridge void*)self);
    const bool hovered = session->hover != nullptr;
    vellum::view::dispatch_drag_exit(*self.rootView, *session);
    if (hovered) [self setNeedsDisplay:YES];
}

// Leave the hovered receiver and forget the session: for a view whose drag can
// no longer end through -draggingExited: or -performDragOperation:.
- (void)pulpEndDragSession {
    const vellum::view::EditorCallScope call;
    auto& sessions = vellum::view::mac_drag_sessions();
    const auto found = sessions.find((__bridge const void*)self);
    if (found == sessions.end()) return;
    const auto session = found->second;
    sessions.erase(found);
    if (!self.rootView) return;
    CFAutorelease(CFRetain((__bridge CFTypeRef)self));
    const bool hovered = session->hover != nullptr;
    vellum::view::dispatch_drag_exit(*self.rootView, *session);
    if (hovered) [self setNeedsDisplay:YES];
}

- (void)viewWillMoveToWindow:(NSWindow*)window {
    [super viewWillMoveToWindow:window];
    if (self.window && window != self.window) [self pulpEndDragSession];
}

- (BOOL)prepareForDragOperation:(id<NSDraggingInfo>)sender {
    (void)sender;
    return YES;
}

- (BOOL)performDragOperation:(id<NSDraggingInfo>)sender {
    if (!self.rootView) return NO;
    CFAutorelease(CFRetain((__bridge CFTypeRef)self));
    @autoreleasepool {
        const vellum::view::EditorCallScope call;
        auto session = vellum::view::mac_drag_session((__bridge void*)self);
        auto data = vellum::view::extract_drop_data(sender);
        const bool hovered = session->hover != nullptr;
        const bool dropped = vellum::view::dispatch_drop(
            *self.rootView, *session, data, [self pulpDropPoint:sender]);
        if (dropped || hovered) [self setNeedsDisplay:YES];
        return dropped ? YES : NO;
    }
}

@end

// A self-retaining NSDraggingSource for outbound file drags (see
// begin_file_drag below). AppKit does NOT keep the source alive for the
// session's lifetime, so the object holds a strong reference to itself and
// clears it when the session ends — scoping its lifetime exactly to the drag
// with no leak and without having to make every host NSView a dragging source.
@interface VellumMirrorFileDragSource : NSObject <NSDraggingSource>
@property (nonatomic, strong) VellumMirrorFileDragSource* keepAlive;
@property (nonatomic) unsigned long long claim;
- (void)holdDrag:(std::shared_ptr<vellum::platform::detail::DragHold>)hold;
@end

@implementation VellumMirrorFileDragSource {
    std::shared_ptr<vellum::platform::detail::DragHold> _hold;
}
- (void)holdDrag:(std::shared_ptr<vellum::platform::detail::DragHold>)hold {
    _hold = std::move(hold);
}
- (NSDragOperation)draggingSession:(NSDraggingSession*)session
    sourceOperationMaskForDraggingContext:(NSDraggingContext)context {
    (void)session;
    (void)context;
    // A dropped file is copied into the destination (DAW import, Finder copy);
    // the source file (a temp export) stays put.
    return NSDragOperationCopy;
}
- (void)draggingSession:(NSDraggingSession*)session movedToPoint:(NSPoint)screenPoint {
    (void)session;
    (void)screenPoint;
    vellum::platform::detail::refresh_system_drag(self.claim, std::chrono::steady_clock::now());
}
- (void)draggingSession:(NSDraggingSession*)session
           endedAtPoint:(NSPoint)screenPoint
              operation:(NSDragOperation)operation {
    (void)session;
    (void)screenPoint;
    (void)operation;
    vellum::platform::detail::end_system_drag(self.claim, std::chrono::steady_clock::now());
    // AppKit is not done with the session when it reports the end, so the
    // source outlives the report before dropping its self-reference.
    namespace drag = vellum::platform::detail;
    VellumMirrorFileDragSource* source = self;
    const std::shared_ptr<drag::DragHold> hold = _hold;
    if (drag::drag_test_switch("VELLUM_TEST_DRAG_RELEASE_AT_END")) {
        drag::drop_drag_objects(hold.get());
        source.keepAlive = nil;
        return;
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,
                                 std::chrono::nanoseconds(drag::drag_hold_times().linger).count()),
                   dispatch_get_main_queue(), ^{
                     drag::drop_drag_objects(hold.get());
                     source.keepAlive = nil;
                   });
}
@end

namespace vellum::view {

static bool begin_file_drag_with(void* native_view, const FileDragRequest& request,
                                 NSEvent* event) {
    @autoreleasepool {
        vellum::platform::detail::keep_binary_loaded(
            reinterpret_cast<const void*>(&vellum::view::begin_file_drag));
        NSView* view = (__bridge NSView*)native_view;
        if (!view || request.file_paths.empty()) return false;

        if (!event) return false;
        switch (event.type) {
            case NSEventTypeLeftMouseDown:
            case NSEventTypeLeftMouseDragged:
            case NSEventTypeRightMouseDown:
            case NSEventTypeRightMouseDragged:
            case NSEventTypeOtherMouseDown:
            case NSEventTypeOtherMouseDragged:
                break;
            default:
                return false;  // no mouse context → can't start a drag
        }

        // As vellum::platform::begin_file_drag: nothing after the release, and
        // a request made while the last drag settles starts afterwards.
        namespace drag = vellum::platform::detail;
        if (!drag::drag_button_down((__bridge void*)event)) return true;
        const auto wait = drag::system_drag_wait(std::chrono::steady_clock::now());
        const auto newest = drag::next_held_drag();
        if (wait.count() > 0) {
            const FileDragRequest later = request;
            const auto nanos = std::chrono::duration_cast<std::chrono::nanoseconds>(wait).count();
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, nanos + NSEC_PER_MSEC),
                           dispatch_get_main_queue(), ^{
                             if (!drag::is_newest_held_drag(newest) || view.window == nil ||
                                 !drag::drag_button_down((__bridge void*)event))
                                 return;
                             NSEvent* latest = [NSApp currentEvent];
                             if (latest.eventNumber != event.eventNumber ||
                                 latest.window != view.window)
                                 latest = event;
                             (void)begin_file_drag_with((__bridge void*)view, later, latest);
                           });
            return true;
        }

        // Anchor the drag image at the current mouse location in the view.
        NSPoint where = [view convertPoint:event.locationInWindow fromView:nil];

        NSMutableArray<NSDraggingItem*>* items = [NSMutableArray array];
        NSWorkspace* ws = [NSWorkspace sharedWorkspace];
        NSFileManager* fm = [NSFileManager defaultManager];
        for (const auto& path : request.file_paths) {
            if (path.empty()) continue;
            NSString* p = [NSString stringWithUTF8String:path.c_str()];
            if (p.length == 0 || ![fm fileExistsAtPath:p]) continue;
            NSURL* url = [NSURL fileURLWithPath:p];
            NSDraggingItem* item =
                [[NSDraggingItem alloc] initWithPasteboardWriter:url];
            NSImage* icon = [ws iconForFile:p];
            NSSize sz = (icon && icon.size.width > 0) ? icon.size
                                                      : NSMakeSize(32, 32);
            NSRect frame = NSMakeRect(where.x - sz.width / 2.0,
                                      where.y - sz.height / 2.0,
                                      sz.width, sz.height);
            [item setDraggingFrame:frame contents:icon];
            [items addObject:item];
#if !__has_feature(objc_arc)
            [item release];
#endif
        }
        if (items.count == 0) return false;  // nothing existed on disk

        // As vellum::platform::begin_file_drag refuses: an earlier system drag
        // still ending.
        const auto claim =
            vellum::platform::detail::claim_system_drag(std::chrono::steady_clock::now(),
                                                       event.eventNumber);
        if (claim == 0) return false;

        VellumMirrorFileDragSource* source = [VellumMirrorFileDragSource new];
        source.claim = claim;
        source.keepAlive = source;  // retained until the session ends
#if !__has_feature(objc_arc)
        [source release];  // keepAlive now holds the only reference
#endif
        NSDraggingSession* session =
            [view beginDraggingSessionWithItems:items event:event source:source];
        if (session == nil) {
            vellum::platform::detail::release_system_drag(claim);
            source.keepAlive = nil;
            return false;
        }
        [source holdDrag:vellum::platform::detail::hold_drag_objects(
                             (__bridge void*)session, (__bridge void*)items,
                             (__bridge void*)view)];
        // As vellum::platform::begin_file_drag does.
        session.animatesToStartingPositionsOnCancelOrFail =
            vellum::platform::detail::drag_test_switch("VELLUM_TEST_DRAG_SLIDE_BACK");
        return true;
    }
}

bool begin_file_drag(void* native_view, const FileDragRequest& request) {
    // NSDraggingSession can only be anchored to the mouse event that initiated
    // it. start_file_drag() is documented as call-from-a-pointer-handler, so the
    // initiating event is NSApp.currentEvent.
    return begin_file_drag_with(native_view, request, [NSApp currentEvent]);
}

bool register_drop_target(void* native_view, DropTarget& target) {
    @autoreleasepool {
        NSView* view = (__bridge NSView*)native_view;
        if (!view) return false;
        [view registerForDraggedTypes:@[
            NSPasteboardTypeFileURL,
            NSPasteboardTypeString
        ]];
        g_drop_targets[native_view] = &target;
        return true;
    }
}

void unregister_drop_target(void* native_view) {
    @autoreleasepool {
        NSView* view = (__bridge NSView*)native_view;
        if (view) [view unregisterDraggedTypes];
        g_drop_targets.erase(native_view);
    }
}

} // namespace vellum::view

#else // !__APPLE__

namespace vellum::view {
bool register_drop_target(void*, DropTarget&) { return false; }
void unregister_drop_target(void*) {}
bool begin_file_drag(void*, const FileDragRequest&) { return false; }
}

#endif
