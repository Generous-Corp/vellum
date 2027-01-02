// iOS plugin view host — UIView-based embedding for AUv3 in iOS hosts

#include <TargetConditionals.h>
// Mirrors plugin_view_host_mac.mm but uses UIKit instead of AppKit.

#include <vellum/view/plugin_view_host.hpp>

#if TARGET_OS_IOS

#import <QuartzCore/QuartzCore.h>
#import <UIKit/UIKit.h>
#include "ios_touch_view.hpp"
#include <algorithm>
#include <atomic>
#include <functional>
#include <vellum/canvas/cg_canvas.hpp>
#include <vellum/view/drag_drop.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/view_lifecycle.hpp>
#include <string>
#include <vector>

// ── VellumIOSDragDrop: UIDrop/UIDrag interaction delegate ──────────────────────
//
// Bridges UIKit's interaction-based drag-and-drop to Vellum's cross-platform
// dispatch core (the same dispatch_drag_*/dispatch_drop used by the mac, win,
// and linux hosts). INBOUND: a UIDropInteraction routes dropped file URLs into
// dispatch_drop() at the drop point. OUTBOUND: a UIDragInteraction starts a
// system drag carrying the files staged by PluginViewHost::start_file_drag().
//
// Paradigm note: UIKit drags are GESTURE-initiated (the system long-press lift
// asks the delegate for items), so unlike AppKit's synchronous
// NSDraggingSession, start_file_drag() cannot begin a drag itself — it ARMS the
// payload that the next lift consumes. hostView + pointTransform convert a
// UIView-space point to Vellum root space: identity for the CPU host, the inverse
// design-viewport map for the GPU (Metal) host.
@interface VellumIOSDragDrop : NSObject <UIDropInteractionDelegate, UIDragInteractionDelegate>
- (instancetype)initWithRoot:(vellum::view::View*)root
                    hostView:(UIView*)hostView
              pointTransform:(vellum::view::Point (^)(vellum::view::Point))xform;
// Arm an outbound drag with these absolute file paths; consumed by the next
// UIKit drag lift. Returns YES if a non-empty payload was staged.
- (BOOL)armOutboundDrag:(const std::vector<std::string>&)paths;
// Drop the root pointer when the host tears down, so an in-flight async drop
// completion never dereferences a destroyed view tree.
- (void)invalidate;
@end

@implementation VellumIOSDragDrop {
    vellum::view::View* _root;                       // not owned
    UIView* _hostView;                             // not owned; host invalidates before teardown
    vellum::view::Point (^_xform)(vellum::view::Point);
    vellum::view::DragSession _session;              // hover state for dispatch_drag_*
    NSMutableArray<NSString*>* _pendingPaths;      // staged outbound payload
    NSTimeInterval _armTime;                       // when _pendingPaths was staged
}

- (instancetype)initWithRoot:(vellum::view::View*)root
                    hostView:(UIView*)hostView
              pointTransform:(vellum::view::Point (^)(vellum::view::Point))xform {
    if (self = [super init]) {
        _root = root;
        _hostView = hostView;
        _xform = [xform copy];
        _pendingPaths = [[NSMutableArray alloc] init];
    }
    return self;
}

- (void)invalidate { _root = nullptr; }

- (void)dealloc {
    [_xform release];
    [_pendingPaths release];
    [super dealloc];
}

- (vellum::view::Point)rootPointFor:(id<UIDropSession>)session {
    CGPoint loc = [session locationInView:_hostView];
    vellum::view::Point pt{static_cast<float>(loc.x), static_cast<float>(loc.y)};
    if (_xform) pt = _xform(pt);
    return pt;
}

- (BOOL)armOutboundDrag:(const std::vector<std::string>&)paths {
    [_pendingPaths removeAllObjects];
    NSFileManager* fm = [NSFileManager defaultManager];
    for (const auto& p : paths) {
        if (p.empty()) continue;
        // Use the filesystem-representation inverse, not stringWithUTF8String:
        // (which returns nil for a non-UTF8 path and would crash addObject:).
        NSString* s = [fm stringWithFileSystemRepresentation:p.c_str() length:p.size()];
        if (s) [_pendingPaths addObject:s];
    }
    _armTime = [NSProcessInfo processInfo].systemUptime;
    return _pendingPaths.count > 0;
}

// ── UIDropInteractionDelegate (inbound) ──────────────────────────────────────

- (BOOL)dropInteraction:(UIDropInteraction *)interaction
       canHandleSession:(id<UIDropSession>)session {
    return [session canLoadObjectsOfClass:[NSURL class]];
}

- (UIDropProposal *)dropInteraction:(UIDropInteraction *)interaction
                   sessionDidUpdate:(id<UIDropSession>)session {
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];  // a callback may close the editor, which lets go of this object
    // Only advertise Copy when a DropReceiver / on_drop actually accepts the
    // point — otherwise the whole view looks droppable and performDrop loads the
    // files just to discard them. dispatch_drag_move forwards to the idempotent
    // dispatch_drag_enter, which returns whether a receiver claimed the hover.
    BOOL accepted = NO;
    if (_root) {
        vellum::view::DropData data;
        data.type = vellum::view::DropData::Type::files;
        // dispatch_drag_enter is idempotent (safe to call on every update) and
        // returns whether a receiver claimed the hover.
        accepted = vellum::view::dispatch_drag_enter(*_root, _session, data,
                                                   [self rootPointFor:session]);
    }
    return [[[UIDropProposal alloc]
        initWithDropOperation:accepted ? UIDropOperationCopy : UIDropOperationCancel] autorelease];
}

- (void)dropInteraction:(UIDropInteraction *)interaction
         sessionDidExit:(id<UIDropSession>)session {
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];  // a callback may close the editor, which lets go of this object
    if (_root) vellum::view::dispatch_drag_exit(*_root, _session);
}

- (void)dropInteraction:(UIDropInteraction *)interaction
            performDrop:(id<UIDropSession>)session {
    if (!_root) return;
    const vellum::view::Point pt = [self rootPointFor:session];
    VellumIOSDragDrop* retainedSelf = [self retain];
    // Completion is delivered on the main queue (UIKit guarantee), so touching
    // the view tree here is thread-safe.
    [session loadObjectsOfClass:[NSURL class]
                     completion:^(NSArray<__kindof id<NSItemProviderReading>> *objects) {
        const vellum::view::EditorCallScope call;
        VellumIOSDragDrop* strongSelf = retainedSelf;
        if (!strongSelf->_root) {
            [retainedSelf release];
            return;
        }
        vellum::view::DropData data;
        data.type = vellum::view::DropData::Type::files;
        for (id obj in objects) {
            if (![obj isKindOfClass:[NSURL class]]) continue;
            NSURL* url = (NSURL*)obj;
            if (!url.isFileURL) continue;
            if (const char* fs = url.fileSystemRepresentation)
                data.file_paths.emplace_back(fs);
        }
        if (!data.file_paths.empty())
            vellum::view::dispatch_drop(*strongSelf->_root, strongSelf->_session, data, pt);
        [retainedSelf release];
    }];
}

// ── UIDragInteractionDelegate (outbound) ─────────────────────────────────────

- (NSArray<UIDragItem *> *)dragInteraction:(UIDragInteraction *)interaction
                  itemsForBeginningSession:(id<UIDragSession>)session {
    // Expire a stale arm: start_file_drag stages paths for the NEXT lift, but if
    // that lift never comes (tap instead of drag, gesture cancelled), the payload
    // must not silently attach to a later unrelated drag. Bound the window so a
    // drag only carries freshly-armed files.
    if (_pendingPaths.count > 0 &&
        [NSProcessInfo processInfo].systemUptime - _armTime > 2.0) {
        [_pendingPaths removeAllObjects];
    }
    if (_pendingPaths.count == 0) return @[];  // nothing armed → no drag begins
    NSMutableArray<UIDragItem*>* items = [NSMutableArray array];
    for (NSString* path in _pendingPaths) {
        NSURL* url = [NSURL fileURLWithPath:path];
        NSItemProvider* provider = [[[NSItemProvider alloc] initWithContentsOfURL:url] autorelease];
        if (!provider) continue;
        [items addObject:[[[UIDragItem alloc] initWithItemProvider:provider] autorelease]];
    }
    [_pendingPaths removeAllObjects];  // consume the staged payload
    return items;
}

@end

// ── VellumPluginUIView: UIView subclass for DAW embedding on iOS ──────────────

@interface VellumPluginUIView : VellumCpuTouchView
// Runs once per display refresh while the view is in a window, with the time that frame
// will be on screen and the display's refresh period.
@property (nonatomic, copy) void (^onFrame)(double time, double period);
@property (nonatomic, copy) void (^onLayout)(void);
// Whether the tree may be painted yet. Until then only the background shows.
@property (nonatomic, copy) BOOL (^mayPresent)(void);
@property (nonatomic, assign) vellum::canvas::Color background;
@end

@implementation VellumPluginUIView {
    CADisplayLink* _frameLink;  // retains this view, so it lives only while the view has a window
}

- (void)dealloc {
    [_onFrame release];
    [_onLayout release];
    [_mayPresent release];
    [super dealloc];
}

- (void)setOnFrame:(void (^)(double, double))onFrame {
    if (onFrame != _onFrame) {
        [_onFrame release];
        _onFrame = [onFrame copy];
    }
    [self updateFrameLink];
}

- (void)layoutSubviews {
    [super layoutSubviews];
    if (_onLayout) _onLayout();
}

- (void)didMoveToWindow {
    [super didMoveToWindow];
    [self updateFrameLink];
}

- (void)updateFrameLink {
    const BOOL wanted = self.window && _onFrame;
    if (wanted == (_frameLink != nil)) return;
    if (wanted) {
        _frameLink = [CADisplayLink displayLinkWithTarget:self selector:@selector(frameTick:)];
        [_frameLink addToRunLoop:[NSRunLoop mainRunLoop] forMode:NSRunLoopCommonModes];
    } else {
        [_frameLink invalidate];
        _frameLink = nil;
    }
}

- (void)frameTick:(CADisplayLink*)link {
    [[self retain] autorelease];  // a callback may close the editor, which lets go of this view
    // The frame may close the editor, which clears the block.
    void (^frame)(double, double) = [[_onFrame retain] autorelease];
    if (frame) frame(link.targetTimestamp, link.duration);
}

- (instancetype)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.contentMode = UIViewContentModeRedraw;
    }
    return self;
}

- (void)drawRect:(CGRect)rect {
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];  // a callback may close the host, which lets go of this view
    CGContextRef ctx = UIGraphicsGetCurrentContext();
    if (!ctx) return;

    CGRect bounds = self.bounds;

    // UIKit has origin at top-left (same as Vellum), but Core Graphics
    // has origin at bottom-left. Flip the coordinate system.
    CGContextSaveGState(ctx);
    CGContextTranslateCTM(ctx, 0, bounds.size.height);
    CGContextScaleCTM(ctx, 1.0, -1.0);

    vellum::canvas::CoreGraphicsCanvas canvas(ctx,
        static_cast<float>(bounds.size.width),
        static_cast<float>(bounds.size.height));

    // Clear background
    canvas.set_fill_color(_background);
    canvas.fill_rect(0, 0,
        static_cast<float>(bounds.size.width),
        static_cast<float>(bounds.size.height));

    if (self.rootView && (!_mayPresent || _mayPresent())) {
        // Layout runs widget callbacks, and one may close the editor, which clears rootView.
        self.rootView->set_bounds({0, 0,
            static_cast<float>(bounds.size.width),
            static_cast<float>(bounds.size.height)});
        if (self.rootView) self.rootView->layout_children();
        if (self.rootView) self.rootView->paint_all(canvas);
        if (self.rootView) vellum::view::View::paint_overlays(canvas, self.rootView);
    }

    CGContextRestoreGState(ctx);
}

// ── Safe area insets ────────────────────────────────────────────────────────

- (void)safeAreaInsetsDidChange {
    [super safeAreaInsetsDidChange];
    [self setNeedsDisplay];
}

@end

static CGRect child_view_frame_in_host(UIView* container,
                                       float x,
                                       float y,
                                       float width,
                                       float height) {
    if (!container) {
        return CGRectZero;
    }

    const CGFloat clipped_width = std::max<CGFloat>(0.0, width);
    const CGFloat clipped_height = std::max<CGFloat>(0.0, height);
    return CGRectMake(x, y, clipped_width, clipped_height);
}

static bool attach_child_view_to_host(UIView* container,
                                      void* child_view_handle,
                                      float x,
                                      float y,
                                      float width,
                                      float height) {
    if (!container || !child_view_handle) {
        return false;
    }

    UIView* child = (__bridge UIView*)child_view_handle;
    if (!child) {
        return false;
    }

    if (child.superview && child.superview != container) {
        [child removeFromSuperview];
    }

    child.frame = child_view_frame_in_host(container, x, y, width, height);
    if (child.superview != container) {
        [container addSubview:child];
    }
    child.hidden = NO;
    return true;
}

static bool set_child_view_bounds_in_host(UIView* container,
                                          void* child_view_handle,
                                          float x,
                                          float y,
                                          float width,
                                          float height) {
    if (!container || !child_view_handle) {
        return false;
    }

    UIView* child = (__bridge UIView*)child_view_handle;
    if (!child || child.superview != container) {
        return false;
    }

    child.frame = child_view_frame_in_host(container, x, y, width, height);
    return true;
}

static void detach_child_view_from_host(UIView* container, void* child_view_handle) {
    if (!container || !child_view_handle) {
        return;
    }

    UIView* child = (__bridge UIView*)child_view_handle;
    if (child && child.superview == container) {
        [child removeFromSuperview];
    }
}

// Mask an attached child view to a visible sub-rectangle expressed in the
// child's OWN top-left [0,0,frame_w,frame_h] box (Vellum convention), so a native
// child inside a scroll region is clipped to its scroll ancestor's viewport
// without resizing (and reflowing) the child. UIView layers are top-left
// origin, so the local clip maps directly. has_clip=false removes any mask.
static bool clip_child_view_in_host(UIView* container,
                                    void* child_view_handle,
                                    bool has_clip,
                                    float x,
                                    float y,
                                    float width,
                                    float height) {
    if (!container || !child_view_handle) {
        return false;
    }
    UIView* child = (__bridge UIView*)child_view_handle;
    if (!child || child.superview != container) {
        return false;
    }

    if (!has_clip) {
        child.layer.mask = nil;
        return true;
    }

    CALayer* mask = child.layer.mask;
    if (!mask) {
        mask = [CALayer layer];
        mask.backgroundColor = [UIColor blackColor].CGColor;  // opaque = visible
    }
    mask.frame = CGRectMake(x, y, std::max<CGFloat>(0.0, width),
                            std::max<CGFloat>(0.0, height));
    child.layer.mask = mask;
    return true;
}

// ── iOSPluginViewHost ─────────────────────────────────────────────────────────

namespace vellum::view {

// The layer's own colour, which shows before the first frame.
static UIColor* ui_color(std::uint32_t rgb) {
    return [UIColor colorWithRed:((rgb >> 16) & 0xFF) / 255.0
                           green:((rgb >> 8) & 0xFF) / 255.0
                            blue:(rgb & 0xFF) / 255.0
                           alpha:1];
}

class IOSPluginViewHost : public PluginViewHost {
public:
    IOSPluginViewHost(View& root, const Options& options)
        : root_(root), size_(options.size) {
        @autoreleasepool {
            root_.set_frame_clock(&frame_clock_);
            CGRect frame = CGRectMake(0, 0, size_.width, size_.height);
            view_ = [[VellumPluginUIView alloc] initWithFrame:frame];
            view_.rootView = &root_;
            view_.background = canvas::Color::hex(options.background_rgb & 0xFFFFFFu);
            view_.backgroundColor = ui_color(options.background_rgb);
            view_.autoresizingMask =
                UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
            view_.mayPresent = ^BOOL { return this->root_presentation_allowed(); };
            view_.onFrame = ^(double time, double period) { this->tick(time, period); };
            view_.onLayout = ^{ this->handle_layout(); };
            // Native drag-and-drop. The CPU view paints at logical 1:1, so a
            // drop point in view space IS root space — no transform needed.
            drag_drop_ = [[VellumIOSDragDrop alloc] initWithRoot:&root_
                                                      hostView:view_
                                                pointTransform:nil];
            [view_ addInteraction:[[[UIDropInteraction alloc] initWithDelegate:drag_drop_] autorelease]];
            UIDragInteraction* drag =
                [[[UIDragInteraction alloc] initWithDelegate:drag_drop_] autorelease];
            drag.enabled = YES;
            [view_ addInteraction:drag];
        }
    }

    ~IOSPluginViewHost() override {
        alive_->store(false, std::memory_order_release);
        root_.set_plugin_view_host(nullptr);
        view_.rootView = nullptr;  // UIKit may keep the view after this host
        view_.onFrame = nil;
        view_.onLayout = nil;
        view_.mayPresent = nil;
        [drag_drop_ invalidate];
        detach();
        // Later, because a touch in the view may be what closes the editor.
        [drag_drop_ autorelease];
        [view_ autorelease];
        root_.set_frame_clock(nullptr);
    }

    // Arm an outbound file drag (drag audio out to Files / another app). On iOS
    // the UIKit drag begins from the user's lift gesture, so this stages the
    // payload for the next UIDragInteraction lift rather than starting a drag
    // synchronously (see VellumIOSDragDrop). Returns false if no files are given.
    bool start_file_drag(const FileDragRequest& request) override {
        if (request.file_paths.empty()) return false;
        return [drag_drop_ armOutboundDrag:request.file_paths] == YES;
    }

    NativeViewHandle native_handle() override {
        return (__bridge void*)view_;
    }

    void attach_to_parent(NativeViewHandle parent) override {
        @autoreleasepool {
            UIView* parent_view = (__bridge UIView*)parent;
            if (parent_view && view_) {
                [parent_view addSubview:view_];
                [view_ setNeedsDisplay];
            }
        }
    }

    bool is_attached() const noexcept override {
        return view_ != nil && view_.superview != nil;
    }

    void detach() override {
        @autoreleasepool {
            if (view_) {
                [view_ removeFromSuperview];
            }
        }
    }

    void repaint() override {
        @autoreleasepool {
            [view_ setNeedsDisplay];
        }
    }

    void set_size(uint32_t width, uint32_t height) override {
        size_ = {width, height};
        @autoreleasepool {
            view_.frame = CGRectMake(0, 0, width, height);
            [view_ setNeedsDisplay];
        }
    }

    void set_idle_callback(std::function<void()> callback) override {
        idle_callback_ = std::move(callback);
    }

    // The same steps as the GPU editor's tick(). UIKit collects the repaints of a tick
    // into one drawRect:, so only an animation has to ask for one here.
    void tick(double time, double period) {
        const EditorCallScope call;
        const auto alive = alive_;  // outlives a host that a callback destroys
        if (const auto idle = idle_callback_) idle();
        if (!alive->load(std::memory_order_acquire)) return;
        frame_pump_.set_nominal_dt(static_cast<float>(period));
        const auto frame = begin_host_frame(&root_, frame_clock_, frame_pump_, time, false);
        if (!alive->load(std::memory_order_acquire) || !frame.should_render) return;
        advance_host_frame(&root_, frame_clock_, frame.dt);
        if (alive->load(std::memory_order_acquire) && frame.animating) repaint();
    }

    void handle_layout() {
        const CGSize bounds = view_.bounds.size;
        if (bounds.width > 0 && bounds.height > 0)
            size_ = {static_cast<uint32_t>(bounds.width), static_cast<uint32_t>(bounds.height)};
    }

    Size get_size() const override {
        return size_;
    }

    bool attach_native_child_view(NativeViewHandle child_view,
                                  float x,
                                  float y,
                                  float width,
                                  float height) override {
        return attach_child_view_to_host(view_, child_view, x, y, width, height);
    }

    bool set_native_child_view_bounds(NativeViewHandle child_view,
                                      float x,
                                      float y,
                                      float width,
                                      float height) override {
        return set_child_view_bounds_in_host(view_, child_view, x, y, width, height);
    }

    void detach_native_child_view(NativeViewHandle child_view) override {
        detach_child_view_from_host(view_, child_view);
    }

    bool set_native_child_view_clip(NativeViewHandle child_view,
                                    bool has_clip,
                                    float x,
                                    float y,
                                    float width,
                                    float height) override {
        return clip_child_view_in_host(view_, child_view, has_clip, x, y, width,
                                       height);
    }

private:
    View& root_;
    Size size_;
    VellumPluginUIView* view_ = nil;
    VellumIOSDragDrop* drag_drop_ = nil;
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    std::function<void()> idle_callback_;
    std::shared_ptr<std::atomic<bool>> alive_ = std::make_shared<std::atomic<bool>>(true);
};

// ── GPU-accelerated iOS plugin view host ─────────────────────────────────

// Close the open `namespace vellum::view {` before pulling in Skia / Dawn /
// Metal headers — otherwise `vellum::render::*` ends up nested as
// `vellum::view::vellum::render::*` and Metal's Objective-C `@protocol`
// declarations land inside a C++ namespace, which the compiler rejects
// ("Objective-C declarations may only appear in global scope"). The
// bug is specific to GPU-enabled iOS configures because CPU-only iOS
// builds never include these headers.
}  // namespace vellum::view

#ifdef VELLUM_HAS_SKIA
#include "include/core/SkMilestone.h"
#include "ios_frame_request.hpp"
#include <vellum/render/gpu_proc_installer.hpp>
#include <vellum/render/gpu_loss.hpp>
#include <vellum/render/gpu_pass.hpp>
#include <vellum/render/gpu_start.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/render_loop.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/window_host.hpp>  // WindowHost::compute_design_viewport_transform
#include <vellum/runtime/log.hpp>
#include <functional>
#include <memory>
#import <QuartzCore/CAMetalLayer.h>
#import <Metal/Metal.h>

namespace vellum::view {

class IOSGpuPluginViewHost;

}  // namespace vellum::view

// Metal-backed UIView for GPU rendering in AUv3 hosts.
//
// Like the mac embedded view, the display link is driven by window-attach,
// not by attach_to_parent — the AUv3 controller adds this view to its own
// hierarchy, so the host wires `onWindowChange` / `onLayout` to start/stop
// the link and re-sync surfaces at the right times.
@interface VellumMetalPluginView : VellumTouchView
@property (nonatomic, copy) void (^onWindowChange)(void);
@property (nonatomic, copy) void (^onLayout)(void);
@end

namespace {

// Walk target→root accumulating each view's origin to convert a root-space
// point into target-local coords. Inverse of the local→window accumulation the
// widget bridge uses when it forwards drags, so offsetX/Y land where a widget
// expects them.
vellum::view::Point ios_root_to_local(vellum::view::Point root_pt, vellum::view::View* target) {
    float lx = root_pt.x, ly = root_pt.y;
    for (vellum::view::View* cur = target; cur; cur = cur->parent()) {
        const auto& b = cur->bounds();
        lx -= b.x;
        ly -= b.y;
    }
    return {lx, ly};
}

// Is `needle` still somewhere under `root`? Walks root DOWN comparing pointer
// identity — it must NEVER dereference `needle` itself, because a captured
// drag target can be destroyed (editor rebuild / JS unmount) between touch
// events. Walking needle→parent would deref the freed pointer; walking
// root→children only touches live nodes and compares addresses. Mirrors
// window_host_mac_geometry.mm's view_is_in_tree.
bool ios_view_in_tree(vellum::view::View* needle, vellum::view::View* root) {
    if (!needle || !root) return false;
    if (needle == root) return true;
    for (size_t i = 0; i < root->child_count(); ++i) {
        if (ios_view_in_tree(needle, root->child_at(i))) return true;
    }
    return false;
}

}  // namespace

@implementation VellumMetalPluginView
+ (Class)layerClass { return [CAMetalLayer class]; }
- (CAMetalLayer *)metalLayer { return (CAMetalLayer *)self.layer; }
- (void)didMoveToWindow {
    [super didMoveToWindow];
    if (self.onWindowChange) self.onWindowChange();
}
- (void)layoutSubviews {
    [super layoutSubviews];
    if (self.onLayout) self.onLayout();
}
@end

// CADisplayLink target — relays the vsync tick to the C++ host.
@interface VellumIOSPluginDisplayLinkTarget : NSObject
@property (nonatomic, assign) vellum::view::IOSGpuPluginViewHost* host;
- (void)tick:(CADisplayLink*)link;
@end

namespace vellum::view {

class IOSGpuPluginViewHost : public PluginViewHost {
public:
    IOSGpuPluginViewHost(View& root, const Options& opts)
        : root_(root), size_(opts.size),
          background_rgb_(opts.background_rgb & 0xFFFFFFu),
          alive_(std::make_shared<std::atomic<bool>>(true)) {
        @autoreleasepool {
            root_.set_frame_clock(&frame_clock_);
            CGRect frame = CGRectMake(0, 0, opts.size.width, opts.size.height);
            metal_view_ = [[VellumMetalPluginView alloc] initWithFrame:frame];
            metal_view_.multipleTouchEnabled = YES;
            metal_view_.backgroundColor = ui_color(background_rgb_);
            metal_view_.rootView = &root_;  // enable touch → JS pointer dispatch
            metal_view_.autoresizingMask =
                UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
            metal_view_.onWindowChange = ^{ this->handle_window_change(); };
            metal_view_.onLayout = ^{ this->handle_layout(); };
            metal_view_.onActive = ^{ start_over(); };

            // Native drag-and-drop. Map a drop point through the Metal view's
            // LIVE pointTransform (the inverse design-viewport map touches use).
            // The block capture must NOT retain the view (a drop must never
            // resurrect a torn-down view). This file compiles under MRC like
            // the mac hosts, where the established non-retaining capture is
            // __block (MRC blocks do not retain __block object variables);
            // __weak would require ARC. The capture is safe because the block
            // only fires from UIKit interactions attached to metal_view_
            // itself, and the destructor invalidates drag_drop_ before the
            // view member is released.
            __block VellumMetalPluginView* weak_view = metal_view_;
            drag_drop_ = [[VellumIOSDragDrop alloc] initWithRoot:&root_
                                                      hostView:metal_view_
                                                pointTransform:^vellum::view::Point(vellum::view::Point p) {
                VellumMetalPluginView* v = weak_view;
                return (v && v.pointTransform) ? v.pointTransform(p) : p;
            }];
            [metal_view_ addInteraction:[[[UIDropInteraction alloc] initWithDelegate:drag_drop_] autorelease]];
            UIDragInteraction* drag =
                [[[UIDragInteraction alloc] initWithDelegate:drag_drop_] autorelease];
            drag.enabled = YES;
            [metal_view_ addInteraction:drag];

            scale_ = current_scale();
            uint32_t pw = static_cast<uint32_t>(opts.size.width * scale_);
            uint32_t ph = static_cast<uint32_t>(opts.size.height * scale_);

            CAMetalLayer* layer = [metal_view_ metalLayer];
            layer.device = [MTLCreateSystemDefaultDevice() autorelease];
            layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
            layer.framebufferOnly = NO;
            layer.drawableSize = CGSizeMake(pw, ph);
            layer.contentsScale = scale_;

            // Current render API: create the Dawn surface, then build the
            // Skia Graphite surface from it (mirrors the mac host). GpuSurface
            // gets PHYSICAL pixels; SkiaSurface gets LOGICAL size + scale.
            // "Not yet" until the pair below actually exists, so a consumer
            // observing mid-construction never reads the null as "CPU host".
            mark_gpu_surface_pending();
            // A plug-in has no app code to register Dawn, so the editor does.
            std::string proc_error;
            if (render::ensure_editor_dawn_procs(&proc_error))
                start_gpu();
            else
                runtime::log_error("Plug-in editor: no GPU painting, Dawn is not available: {}",
                                   proc_error);
            // Publish the decided state exactly once, either way.
            publish_gpu_surface(gpu_surface_.get(),
                                gpu_surface_ && skia_surface_
                                    ? GpuSurfaceState::ready
                                    : GpuSurfaceState::unavailable);
        }
    }

    ~IOSGpuPluginViewHost() override {
        alive_->store(false, std::memory_order_release);
        root_.set_plugin_view_host(nullptr);
        stop_display_link();
        @autoreleasepool {
            // Clear the pointTransform block BEFORE this C++ object is freed —
            // it captures `this` raw, and a touch delivered to a retained view
            // after host disposal would otherwise call into freed memory
            // (mirrors the mac plugin host). Drop rootView for the same reason.
            metal_view_.pointTransform = nil;
            metal_view_.rootToViewTransform = nil;
            metal_view_.rootView = nullptr;
            metal_view_.onWindowChange = nil;
            metal_view_.onLayout = nil;
            metal_view_.onActive = nil;
            [drag_drop_ invalidate];
            [metal_view_ removeFromSuperview];
        }
        // Publish the teardown while the surfaces are still alive, so a
        // consumer holding the raw pointer drops it here rather than on its
        // next frame.
        publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
        release_gpu();
        // Later, because a touch in the view may be what closes the editor.
        [drag_drop_ autorelease];
        [metal_view_ autorelease];
        root_.set_frame_clock(nullptr);
    }

    NativeViewHandle native_handle() override { return (__bridge void*)metal_view_; }

    // Arm an outbound file drag — consumed by the next UIKit drag lift (UIKit
    // drags are gesture-initiated; see VellumIOSDragDrop). Returns false if empty.
    bool start_file_drag(const FileDragRequest& request) override {
        if (request.file_paths.empty()) return false;
        return [drag_drop_ armOutboundDrag:request.file_paths] == YES;
    }

    void attach_to_parent(NativeViewHandle parent) override {
        @autoreleasepool {
            UIView* pv = (__bridge UIView*)parent;
            if (pv && metal_view_) {
                [pv addSubview:metal_view_];
                // Display link starts via -didMoveToWindow → handle_window_change().
                start_over();
            }
        }
    }

    bool is_attached() const noexcept override {
        return metal_view_ != nil && metal_view_.superview != nil;
    }

    void detach() override {
        @autoreleasepool {
            stop_display_link();
            [metal_view_ removeFromSuperview];
        }
    }

    void repaint() override {
        needs_repaint_.store(true, std::memory_order_relaxed);
    }

    /// `frame_time` is the CADisplayLink's own targetTimestamp (the moment this
    /// frame will be on screen), in the CACurrentMediaTime timebase. Everything
    /// time-integrating is advanced by ONE measured dt derived from it — on a
    /// 120 Hz iPad the old hardcoded 1/60 ran every animation at double speed.
    /// Seed the pump's nominal (first-frame / wake) interval from the display's
    /// real refresh period. Called by the CADisplayLink target.
    void set_nominal_frame_dt(float dt) { frame_pump_.set_nominal_dt(dt); }

    void tick(double frame_time) {
        const EditorCallScope call;
        const auto alive = alive_;  // outlives a host that a callback destroys
        if (!alive->load(std::memory_order_acquire)) return;
        // Pump idle (scripted poll: async results, timers, rAF) FIRST so any
        // request_repaint they trigger is seen below.
        if (const auto idle = idle_callback_) idle();
        if (!alive->load(std::memory_order_acquire)) return;

        const auto tick_result = begin_host_frame(
            &root_, frame_clock_, frame_pump_, frame_time,
            needs_repaint_.load(std::memory_order_relaxed));
        if (!alive->load(std::memory_order_acquire)) return;
        if (tick_result.should_render) {
            advance_host_frame(&root_, frame_clock_, tick_result.dt);
            if (!alive->load(std::memory_order_acquire)) return;
            needs_repaint_.store(true, std::memory_order_relaxed);
        }
        const auto now = render::FrameRetry::Clock::now();
        if (gpu_lost()) replace_lost_gpu(now);
        else if (gpu_start_.take_due(now)) restart_gpu(now);
        if (!alive->load(std::memory_order_acquire)) return;
        // Until resume_presentation() callbacks run, but nothing is drawn.
        if (!root_presentation_allowed()) return;
        const bool draw = take_frame_request(needs_repaint_, retry_, now);
        render::apply_display_rate_change((__bridge void*)display_link_,
                                          rate_boost_.on_vsync(draw));
        if (draw && gpu_surface_ && skia_surface_) {
            lay_out();
            if (!alive->load(std::memory_order_acquire)) return;
        }
        if (draw) settle_retry(retry_, render_frame(), now);
    }

    void set_size(uint32_t w, uint32_t h) override {
        size_ = {w, h};
        @autoreleasepool {
            metal_view_.frame = CGRectMake(0, 0, w, h);
            scale_ = current_scale();
            [metal_view_ metalLayer].contentsScale = scale_;
            [metal_view_ metalLayer].drawableSize = CGSizeMake(w * scale_, h * scale_);
            // Resize parity: GpuSurface PHYSICAL, SkiaSurface LOGICAL + scale.
            if (gpu_surface_) {
                gpu_surface_->resize(static_cast<uint32_t>(w * scale_),
                                     static_cast<uint32_t>(h * scale_));
            }
            if (skia_surface_) {
                skia_surface_->resize(w, h, static_cast<float>(scale_));
            }
        }
        restart_frames(needs_repaint_, retry_);
    }

    Size get_size() const override { return size_; }

    bool is_gpu_backed() const override {
        return gpu_surface_ != nullptr && skia_surface_ != nullptr &&
               skia_surface_->is_available();
    }

    // Mirrors WindowHost::gpu_surface() so a scripted UI mounted inside an
    // AUv3 editor can route navigator.gpu / canvas.getContext('webgpu')
    // through the same wgpu::Surface that paints the editor.
    render::GpuSurface* gpu_surface() const override {
        return gpu_surface_.get();
    }

    GpuCacheUsage gpu_cache_usage() const override {
        if (!skia_surface_)
            return {};
        const auto bytes = skia_surface_->gpu_cache_bytes();
        return {bytes.budgeted, bytes.purgeable};
    }

    void release_gpu_caches() override {
        if (skia_surface_)
            skia_surface_->trim_gpu_resources(render::SkiaSurface::TrimLevel::everything());
    }

    void set_idle_callback(std::function<void()> callback) override {
        idle_callback_ = std::move(callback);
    }

    // ── Design viewport (mirrors MacGpuPluginViewHost) ──────────────────────
    // The AU iOS view controller pins the editor to the plug-in's design size
    // (e.g. the Three.js demo's 540×720 shell) and lets the host scale that up
    // to the editor pane. Before this override these calls were base no-ops, so
    // the design rendered at native size in the pane's top-left. render_frame()
    // now lays the root out at the design size and applies an aspect-correct
    // translate+scale; touch points get the inverse via window_to_root_point().
    void set_fixed_aspect_ratio(float ratio) override {
        // Plugin hosts don't own the OS window — the DAW enforces aspect via
        // the per-format resize-hint path. Stored for API parity.
        fixed_aspect_ratio_ = ratio;
    }

    void set_design_viewport(float design_w, float design_h) override {
        design_viewport_w_ = design_w;
        design_viewport_h_ = design_h;
        @autoreleasepool {
            if (design_w > 0.0f && design_h > 0.0f) {
                __block IOSGpuPluginViewHost* host = this;
                metal_view_.pointTransform = ^vellum::view::Point(vellum::view::Point pt) {
                    return host->window_to_root_point(pt);
                };
                metal_view_.rootToViewTransform = ^vellum::view::Point(vellum::view::Point pt) {
                    float sx, sy, tx, ty;
                    const auto size = host->metal_view_.bounds.size;
                    if (!WindowHost::compute_design_viewport_transform(
                            static_cast<float>(size.width), static_cast<float>(size.height),
                            host->design_viewport_w_, host->design_viewport_h_,
                            sx, sy, tx, ty, host->design_top_align_)) return pt;
                    return vellum::view::Point{pt.x * sx + tx, pt.y * sy + ty};
                };
            } else {
                metal_view_.pointTransform = nil;
                metal_view_.rootToViewTransform = nil;
            }
        }
        needs_repaint_.store(true, std::memory_order_relaxed);
    }

    void set_design_viewport_top_align(bool top_align) override {
        design_top_align_ = top_align;
        needs_repaint_.store(true, std::memory_order_relaxed);
    }

    Point window_to_root_point(Point pt) const override {
        // One shared inverse (WAH-10). This was byte-identical in the two
        // macOS plug-in hosts, the iOS host and the Windows host; four copies
        // of an inverse letterbox transform is four chances to drift from the
        // paint-side transform, and that drift shows up as clicks landing on
        // the wrong control rather than as an obvious coordinate bug.
        return WindowHost::design_viewport_window_to_root(
            pt, static_cast<float>(size_.width), static_cast<float>(size_.height),
            design_viewport_w_, design_viewport_h_, design_top_align_);
    }

    bool attach_native_child_view(NativeViewHandle child_view,
                                  float x,
                                  float y,
                                  float width,
                                  float height) override {
        return attach_child_view_to_host(metal_view_, child_view, x, y, width, height);
    }

    bool set_native_child_view_bounds(NativeViewHandle child_view,
                                      float x,
                                      float y,
                                      float width,
                                      float height) override {
        return set_child_view_bounds_in_host(metal_view_, child_view, x, y, width, height);
    }

    void detach_native_child_view(NativeViewHandle child_view) override {
        detach_child_view_from_host(metal_view_, child_view);
    }

    bool set_native_child_view_clip(NativeViewHandle child_view,
                                    bool has_clip,
                                    float x,
                                    float y,
                                    float width,
                                    float height) override {
        return clip_child_view_in_host(metal_view_, child_view, has_clip, x, y,
                                       width, height);
    }

private:
    View& root_;
    Size size_;
    std::uint32_t background_rgb_ = kEditorHostClearRgb;  ///< Options::background_rgb
    VellumMetalPluginView* metal_view_ = nil;
    VellumIOSDragDrop* drag_drop_ = nil;
    std::unique_ptr<render::GpuSurface> gpu_surface_;
    std::unique_ptr<render::SkiaSurface> skia_surface_;
    FrameClock frame_clock_;
    // Measured-dt source, fed by the CADisplayLink's targetTimestamp.
    HostFramePump frame_pump_;
    std::atomic<bool> needs_repaint_{false};
    // Redraws a failed frame after a delay, a limited number of times.
    render::FrameRetry retry_;
    // An editor whose first start fails is replaced by one that draws on the CPU,
    // so this only repeats a start that follows a lost GPU.
    render::GpuStart gpu_start_;
    render::GpuDevice gpu_device_;  // gpu_surface_'s, to ask whether it was lost
    render::GpuLossRecovery gpu_loss_;
    // Requests the panel maximum frame rate while frames are drawn.
    render::DisplayRateBoost rate_boost_;
    CADisplayLink* display_link_ = nil;
    VellumIOSPluginDisplayLinkTarget* display_link_target_ = nil;
    std::function<void()> idle_callback_;
    CGFloat scale_ = 1.0;
    // Design viewport: when (>0, >0) the root paints at design size and the
    // Skia canvas applies translate+scale to fit the host bounds; touch coords
    // are inverse-mapped via window_to_root_point().
    float design_viewport_w_ = 0.0f;
    float design_viewport_h_ = 0.0f;
    float fixed_aspect_ratio_ = 0.0f;
    bool design_top_align_ = false;
    // Liveness token (parity with the mac host). CADisplayLink ticks run on
    // the main run loop and stop on -invalidate, but the token makes a racing
    // teardown safe and matches the cross-platform contract.
    std::shared_ptr<std::atomic<bool>> alive_;

    // Prefer the view's window-screen scale; fall back to the view's own
    // content scale, then the main screen. Updated on layout / window change.
    CGFloat current_scale() const {
        if (metal_view_.window && metal_view_.window.screen)
            return metal_view_.window.screen.scale;
        if (metal_view_)
            return metal_view_.contentScaleFactor;
        return UIScreen.mainScreen.scale;
    }


    void handle_window_change() {
        if (metal_view_.window) {
            scale_ = current_scale();
            start_display_link();
            restart_frames(needs_repaint_, retry_);
        } else {
            stop_display_link();
        }
    }

    void handle_layout() {
        const CGFloat new_scale = current_scale();
        const CGSize bounds = metal_view_.bounds.size;
        const uint32_t w = static_cast<uint32_t>(bounds.width);
        const uint32_t h = static_cast<uint32_t>(bounds.height);
        if (new_scale != scale_ || w != size_.width || h != size_.height) {
            if (w > 0 && h > 0) set_size(w, h);
        }
    }

    void start_display_link() {
        if (display_link_) return;
        // The editor was not being pumped while the link was stopped: the first
        // frame after a (re)start is a resume, not a multi-second frame.
        frame_pump_.suspend();
        @autoreleasepool {
            display_link_target_ = [[VellumIOSPluginDisplayLinkTarget alloc] init];
            display_link_target_.host = this;
            display_link_ = [CADisplayLink displayLinkWithTarget:display_link_target_
                                                        selector:@selector(tick:)];
            [display_link_ addToRunLoop:[NSRunLoop mainRunLoop]
                                forMode:NSRunLoopCommonModes];
        }
    }

    void stop_display_link() {
        frame_pump_.suspend();
        render::apply_display_rate_change((__bridge void*)display_link_, rate_boost_.on_stop());
        @autoreleasepool {
            if (display_link_) {
                [display_link_ invalidate];
                display_link_ = nil;
            }
            if (display_link_target_) {
                display_link_target_.host = nullptr;
                [display_link_target_ autorelease];  // its tick may be running
                display_link_target_ = nil;
            }
        }
    }

    // Creates the surfaces at the editor's present size. False leaves neither.
    // GpuSurface takes physical pixels, SkiaSurface the logical size and the scale.
    bool start_gpu() {
        gpu_surface_ = render::GpuSurface::create_dawn();
        render::GpuSurface::Config gpu_cfg{};
        gpu_cfg.width = static_cast<uint32_t>(size_.width * scale_);
        gpu_cfg.height = static_cast<uint32_t>(size_.height * scale_);
        gpu_cfg.native_surface_handle = (__bridge void*)[metal_view_ metalLayer];
        if (gpu_surface_ && gpu_surface_->initialize(gpu_cfg)) {
            render::SkiaSurface::Config skia_cfg{};
            skia_cfg.width = size_.width;
            skia_cfg.height = size_.height;
            skia_cfg.scale_factor = static_cast<float>(scale_);
            skia_surface_ = render::SkiaSurface::create(*gpu_surface_, skia_cfg);
            if (skia_surface_ && watch_gpu()) return true;
        }
        release_gpu();
        return false;
    }

    bool gpu_lost() const { return gpu_surface_ && gpu_device_.is_lost(); }

    // Keeps the new surface's device, to notice when it is lost.
    bool watch_gpu() {
        auto device = render::GpuDevice::from_surface(*gpu_surface_);
        if (!device) return false;
        gpu_device_ = std::move(device).value();
        return true;
    }

    void release_gpu() {
        gpu_device_ = {};
        skia_surface_.reset();
        gpu_surface_.reset();
    }

    // Whoever draws with the surface hears that it goes while it still exists, and
    // may destroy this host then. The layer takes one surface at a time.
    void replace_lost_gpu(render::GpuStart::Clock::time_point now) {
        const auto alive = alive_;
        const bool again = gpu_loss_.may_restart();
        if (again)
            runtime::log_warn("Plug-in editor: the GPU was lost, starting it again");
        else
            runtime::log_error("Plug-in editor: the GPU was lost again and again; the editor "
                               "tries once more when the app becomes active");
        publish_gpu_surface(nullptr,
                            again ? GpuSurfaceState::pending : GpuSurfaceState::unavailable);
        if (!alive->load(std::memory_order_acquire)) return;
        release_gpu();
        if (again) restart_gpu(now);
    }

    // May destroy this host, through publish_gpu_surface().
    void restart_gpu(render::GpuStart::Clock::time_point now) {
        if (gpu_start_.attempt(now, [this] { return start_gpu(); })) {
            restart_frames(needs_repaint_, retry_);
            publish_gpu_surface(gpu_surface_.get(), GpuSurfaceState::ready);
        } else if (!gpu_start_.pending()) {
            runtime::log_error("Plug-in editor: the GPU did not start again");
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
        }
    }

    // For an editor that is attached or whose app becomes active.
    void start_over() {
        gpu_loss_.reset();
        if (!skia_surface_) gpu_start_.allow_retries(render::GpuStart::Clock::now());
        restart_frames(needs_repaint_, retry_);
    }

    bool design_transform(float& sx, float& sy, float& tx, float& ty) const {
        return design_viewport_w_ > 0.0f && design_viewport_h_ > 0.0f &&
               WindowHost::compute_design_viewport_transform(
                   static_cast<float>(size_.width), static_cast<float>(size_.height),
                   design_viewport_w_, design_viewport_h_, sx, sy, tx, ty, design_top_align_);
    }

    // Runs widget callbacks, and one may destroy this host. So it comes before the frame.
    // With a design viewport the root keeps the design size, and painting scales it.
    void lay_out() {
        const auto alive = alive_;
        float sx, sy, tx, ty;
        if (design_transform(sx, sy, tx, ty))
            root_.set_bounds({0, 0, design_viewport_w_, design_viewport_h_});
        else
            root_.set_bounds({0, 0, static_cast<float>(size_.width), static_cast<float>(size_.height)});
        if (alive->load(std::memory_order_acquire)) root_.layout_children();
    }

    render::FrameOutcome render_frame() {
        if (!gpu_surface_ || !skia_surface_) return render::FrameOutcome::failed;
        if (!gpu_surface_->begin_frame()) return render::FrameOutcome::failed;

        auto* cv = skia_surface_->begin_frame();
        if (cv) {
            const float bw = static_cast<float>(size_.width);
            const float bh = static_cast<float>(size_.height);
            // The editor's own background first, at host bounds: the whole
            // frame until the document mounts, the letterbox bars after.
            cv->set_fill_color(canvas::Color::hex(background_rgb_));
            cv->fill_rect(0, 0, bw, bh);

            float sx, sy, tx, ty;
            const bool has_viewport = design_transform(sx, sy, tx, ty);

            if (has_viewport) {
                // Pin the root to the design size and scale the painted output
                // up to the host bounds. Mouse/touch input inverse-maps
                // window→root via window_to_root_point() before hit_test, so
                // paint + input stay consistent. paint_overlays MUST run inside
                // the transform (overlays draw in root coords). Mirrors
                // MacGpuPluginViewHost::paint_scene.
                const int saved = cv->save_count();
                cv->save();
                cv->translate(tx, ty);
                cv->scale(sx, sy);
                root_.paint_all(*cv);
                View::paint_overlays(*cv, &root_);
                cv->restore_to_count(saved);
            } else {
                root_.paint_all(*cv);
                View::paint_overlays(*cv, &root_);
            }
        }

#if SK_MILESTONE >= 160
        const auto submitted =
            cv ? skia_surface_->end_frame() : skia_surface_->last_frame_outcome();
        const auto outcome = skia_surface_->present_frame(*gpu_surface_, submitted);
        // Dawn takes work for a lost GPU without an error, and shows nothing.
        if (gpu_lost()) return render::FrameOutcome::failed;
        // A rejected frame shows nothing either, so the tries for a lost GPU stay used.
        if (render::frame_reached_output(outcome)) gpu_loss_.frame_shown();
        return outcome;
#else
        skia_surface_->end_frame();
        gpu_surface_->end_frame();
        return render::FrameOutcome::presented;
#endif
    }
};

}  // namespace vellum::view

@implementation VellumIOSPluginDisplayLinkTarget
- (void)tick:(CADisplayLink*)link {
    if (!_host) return;
    // targetTimestamp is when this frame will actually be displayed; it is the
    // interval the user perceives, and it stays right when the callback is
    // delivered late. `duration` is this display's nominal frame period (1/120
    // on a ProMotion iPad) — seed the pump with it so the first / wake frame
    // advances by one real frame of THIS display.
    if (link.duration > 0) _host->set_nominal_frame_dt(static_cast<float>(link.duration));
    const double frame_time = link.targetTimestamp > 0 ? link.targetTimestamp
                                                       : CACurrentMediaTime();
    _host->tick(frame_time);
}
@end

#endif // VELLUM_HAS_SKIA

namespace vellum::view::detail {

// PluginViewHost::create() (src/plugin_view_host.cpp) calls this and binds the
// host it returns to the view tree.
std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(
    View& root, const PluginViewHost::Options& options) {
#ifdef VELLUM_HAS_SKIA
    if (options.use_gpu) {
        auto host = std::make_unique<IOSGpuPluginViewHost>(root, options);
        if (host->is_gpu_backed()) return host;
        // GPU init failed — fall back to the CoreGraphics host so the editor
        // never disappears. The runtime scream-guard in the adapter
        // (`warn_if_unexpected_cpu_fallback`) logs the mismatch loudly.
    }
#endif
    return std::make_unique<IOSPluginViewHost>(root, options);
}

} // namespace vellum::view::detail

#endif // TARGET_OS_IOS
