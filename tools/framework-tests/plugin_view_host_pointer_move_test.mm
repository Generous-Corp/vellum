// A plug-in editor's view draws nothing through AppKit: the host schedules
// every frame itself. A repaint request from a pointer move therefore goes to
// the host only, and never marks the view for AppKit's display pass, which
// would cost work on every move and draw nothing. The move still gets its
// frame.
//
// The editor attaches into a borderless window that is never ordered in.

// timing-stress-exempt: the run loop spin only lets queued events drain for a bounded span; no check depends on how long anything took.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#include <objc/message.h>
#include <objc/runtime.h>

#include <cstdio>
#include <memory>
#include <string>

namespace {

using namespace vellum::view;

class Counter : public View {
public:
    void paint(vellum::canvas::Canvas&) override { ++paints; }
    int paints = 0;
};

// AppKit invalidations of one view: calls that reach NSView's own
// -setNeedsDisplay:, whatever subclass the view is.
NSView* g_watched = nil;
int g_appkit_invalidations = 0;
IMP g_nsview_set_needs_display = nullptr;

void watch_appkit_invalidations(NSView* view) {
    g_watched = view;
    if (g_nsview_set_needs_display) return;
    Method m = class_getInstanceMethod([NSView class], @selector(setNeedsDisplay:));
    g_nsview_set_needs_display = method_getImplementation(m);
    id block = ^(NSView* self_view, BOOL needs) {
        if (self_view == g_watched && needs) ++g_appkit_invalidations;
        reinterpret_cast<void (*)(id, SEL, BOOL)>(g_nsview_set_needs_display)(
            self_view, @selector(setNeedsDisplay:), needs);
    };
    method_setImplementation(m, imp_implementationWithBlock(block));
}

void run_main_loop_for(double seconds) {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while ([end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

NSEvent* move_to(NSView* view, NSWindow* window, CGFloat x, CGFloat y_from_top) {
    const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
    const NSPoint in_window = [view convertPoint:in_view toView:nil];
    return [NSEvent mouseEventWithType:NSEventTypeMouseMoved
                              location:in_window
                         modifierFlags:0
                             timestamp:0
                          windowNumber:window.windowNumber
                               context:nil
                           eventNumber:0
                            clickCount:0
                              pressure:0];
}

FRAMEWORK_TEST(pointer_moves_repaint_through_the_host_without_appkit_invalidation) {
    Counter root;
    PluginViewHost::Options options;
    options.size = {200, 100};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    if (!host || !host->gpu_surface()) return;
    // Never ordered in: nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 200, 100)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                   backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    NSView* view = (__bridge NSView*)host->native_handle();
    host->attach_to_parent((__bridge void*)window.contentView);
    CHECK(!window.visible);
    run_main_loop_for(0.2);

    watch_appkit_invalidations(view);
    g_appkit_invalidations = 0;
    // Control: an invalidation that does reach NSView is counted.
    objc_super as_nsview{view, [NSView class]};
    reinterpret_cast<void (*)(objc_super*, SEL, BOOL)>(objc_msgSendSuper)(
        &as_nsview, @selector(setNeedsDisplay:), YES);
    const int direct = g_appkit_invalidations;
    run_main_loop_for(0.1);

    const int paints = root.paints;
    g_appkit_invalidations = 0;
    for (int i = 0; i < 20; ++i) [view mouseMoved:move_to(view, window, 10 + i * 8, 50)];
    const int from_moves = g_appkit_invalidations;
    run_main_loop_for(0.2);
    const int moved_paints = root.paints - paints;
    std::printf("AppKit invalidations: direct %d, from 20 moves %d; paints after the moves %d\n",
                direct, from_moves, moved_paints);

    CHECK(direct == 1);
    CHECK(from_moves == 0);
    // The moves still asked the host for a frame, and got one.
    CHECK(moved_paints >= 1);

    g_watched = nil;
    host->detach();
    host.reset();
    [window close];
}

}  // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        [NSApplication sharedApplication];
        return framework_test::run_all();
    }
}
