// window_host_mac_metal_view.mm — CAMetalLayer-backed NSView seam for the
// standalone GPU host. It deliberately owns no MacGpuWindowHost state.

#include "window_host_mac_metal_view.h"
#include "mac_gpu_host_config.h"
#include "window_host_mac_internal.hpp"

#if TARGET_OS_OSX && PULP_VIEW_MAC_GPU_HOST

#include <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <cstdio>
#include <objc/runtime.h>
#include <objc/message.h>
#include <pthread.h>

// Metal drops its last reference to a presented drawable from the command
// buffer's scheduled handler, on a dispatch worker thread, and the drawable's
// release touches its layer there. That opens an implicit Core Animation
// transaction on a thread with no run loop: it is never committed, and it
// keeps the layer, and the surfaces of its drawables, alive until the worker
// exits, which a busy process may never let happen. Every closed editor left
// one such layer behind. The drawable's presented handler runs on that same
// worker after the release, so it commits the transaction there. Metal can
// still touch the layer on the worker after the handler returns; the next
// presented handler to run on that worker commits that, so a closed layer
// can linger until then but closed layers do not accumulate.
//
// The handler must not flush on the main thread. -[CAMetalLayer
// setDrawableSize:] can run a waiting drawable's presented handler there, while
// it holds the layer's lock (seen in a host linked against an older macOS SDK).
// A flush then commits, AppKit lays out, the host resizes the editor again, the
// same layer takes its lock a second time and the process aborts. The main run
// loop commits the thread's transaction itself.
namespace {

id<CAMetalDrawable> next_drawable_committing_on_present(id self, SEL cmd) {
    objc_super super_layer{self, [CAMetalLayer class]};
    id<CAMetalDrawable> drawable =
        reinterpret_cast<id (*)(objc_super*, SEL)>(objc_msgSendSuper)(&super_layer, cmd);
    // The handler captures nothing, so it cannot keep the drawable alive.
    [drawable addPresentedHandler:^(id<MTLDrawable>) {
        if (pthread_main_np() == 0) [CATransaction flush];
    }];
    return drawable;
}

// One class per image: the name carries this image's address of the method,
// so two plug-ins' copies of this file never register the same class.
Class metal_layer_class() {
    static Class cls = [] {
        char name[96];
        std::snprintf(name, sizeof name, "VellumMirrorMetalLayer_%p",
                      reinterpret_cast<void*>(&next_drawable_committing_on_present));
        if (Class existing = objc_getClass(name)) return existing;
        Class c = objc_allocateClassPair([CAMetalLayer class], name, 0);
        class_addMethod(c, @selector(nextDrawable),
                        reinterpret_cast<IMP>(next_drawable_committing_on_present), "@@:");
        objc_registerClassPair(c);
        return c;
    }();
    return cls;
}

} // namespace

@implementation VellumMirrorMetalView

- (instancetype)initWithFrame:(NSRect)frame {
    return [self initWithFrame:frame createsDevice:YES];
}

- (instancetype)initWithFrame:(NSRect)frame createsDevice:(BOOL)createsDevice {
    self = [super initWithFrame:frame];
    if (self) {
        self.hostOwnsRootLayout = YES;
        self.wantsLayer = YES;

        CAMetalLayer* layer = [metal_layer_class() layer];
        if (createsDevice) {
            id<MTLDevice> device = MTLCreateSystemDefaultDevice();
            layer.device = device;
#if !__has_feature(objc_arc)
            // MTLCreateSystemDefaultDevice returns a +1 reference; the layer holds its own.
            [device release];
#endif
        }
        layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
        layer.framebufferOnly = NO;
        CGFloat scale =
            self.window ? self.window.backingScaleFactor : [NSScreen mainScreen].backingScaleFactor;
        layer.contentsScale = scale;
        CGSize backing = NSMakeSize(frame.size.width * scale, frame.size.height * scale);
        layer.drawableSize = backing;

        layer.opaque = YES;
        layer.backgroundColor = vellum::view::mac_host::cg_host_clear_color();
        layer.contentsGravity = kCAGravityTopLeft;

        self.layer = layer;
        _metalLayer = layer;
    }
    return self;
}

#if !__has_feature(objc_arc)
- (void)dealloc {
    // Compiled without ARC: the copied blocks capture host state and must be
    // released with the view.
    self.repaintBlock = nil;
    self.backingChangedBlock = nil;
    self.frameChangedBlock = nil;
    [super dealloc];
}
#endif

- (BOOL)wantsUpdateLayer {
    return YES;
}

// The backing layer shows this colour until the first Metal frame lands and
// whenever a resize empties the drawable, so it follows the window's declared
// background rather than staying at the framework default seeded in -init.
- (void)setBackgroundRGB:(uint32_t)rgb {
    [super setBackgroundRGB:rgb];
    CGColorRef color = vellum::view::mac_host::cg_color_from_rgb(rgb);
    _metalLayer.backgroundColor = color;
    CGColorRelease(color);
}

- (void)updateLayer {
    // Metal frames are produced by MacGpuWindowHost::render_frame from its
    // display-link callback; AppKit must not paint over the retained layer.
}

- (void)drawRect:(NSRect)dirtyRect {
    (void)dirtyRect;
}

- (void)setNeedsDisplay:(BOOL)needsDisplay {
    [super setNeedsDisplay:needsDisplay];
    if (needsDisplay && self.repaintBlock)
        self.repaintBlock();
}

- (void)setFrameSize:(NSSize)newSize {
    const NSSize oldSize = self.frame.size;
    self.resizeCoverGeneration += 1;
    const BOOL expandingLiveResize =
        (self.inLiveResize || self.pulpLiveResizeActive) &&
        (newSize.width > oldSize.width || newSize.height > oldSize.height);
    const BOOL unchangedLiveResize = (self.inLiveResize || self.pulpLiveResizeActive) &&
                                     newSize.width == oldSize.width &&
                                     newSize.height == oldSize.height;
    if (expandingLiveResize) {
        self.metalLayer.contentsGravity = kCAGravityResize;
    } else if (!unchangedLiveResize) {
        self.metalLayer.contentsGravity = kCAGravityTopLeft;
    }
    [super setFrameSize:newSize];
    CGFloat scale =
        self.window ? self.window.backingScaleFactor : [NSScreen mainScreen].backingScaleFactor;
    self.metalLayer.contentsScale = scale;
    self.metalLayer.drawableSize = CGSizeMake(newSize.width * scale, newSize.height * scale);
    if (self.frameChangedBlock) self.frameChangedBlock();
}

- (void)viewWillStartLiveResize {
    [super viewWillStartLiveResize];
    self.pulpLiveResizeActive = YES;
}

- (void)viewDidEndLiveResize {
    [super viewDidEndLiveResize];
    self.pulpLiveResizeActive = NO;
    [self releaseResizeCoverAfterPresent];
}

- (void)releaseResizeCoverAfterPresent {
    const NSUInteger generation = self.resizeCoverGeneration;
    VellumMirrorMetalView* view = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 64 * NSEC_PER_MSEC), dispatch_get_main_queue(),
                   ^{
                     if (view.resizeCoverGeneration == generation)
                         view.metalLayer.contentsGravity = kCAGravityTopLeft;
                   });
}

- (void)viewDidChangeBackingProperties {
    [super viewDidChangeBackingProperties];
    CGFloat scale =
        self.window ? self.window.backingScaleFactor : [NSScreen mainScreen].backingScaleFactor;
    self.metalLayer.contentsScale = scale;
    CGSize backing = CGSizeMake(self.bounds.size.width * scale, self.bounds.size.height * scale);
    self.metalLayer.drawableSize = backing;
    if (self.backingChangedBlock)
        self.backingChangedBlock();
}

@end

#endif // TARGET_OS_OSX && PULP_VIEW_MAC_GPU_HOST
