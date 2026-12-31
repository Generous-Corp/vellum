// iOS window host — UIWindow-based standalone window for Vellum apps

#include <TargetConditionals.h>
// Mirrors window_host_mac.mm but uses UIKit instead of AppKit.

#include <vellum/view/window_host.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/view_lifecycle.hpp>
#include <vellum/events/main_thread_dispatcher.hpp>

#if TARGET_OS_IOS

#include <vellum/canvas/cg_canvas.hpp>
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#include "ios_touch_view.hpp"
#include <atomic>
#include <memory>
#include <utility>

// ── VellumRootView: UIView subclass that paints the View tree ─────────────────

// Forward declaration from ios_accessibility_bridge.mm
namespace vellum::view {
NSArray<UIAccessibilityElement *>* create_accessibility_elements(View& root, UIView* container);
}

static vellum::events::MainThreadDispatcher::Backend make_uikit_main_thread_backend() {
    return {
        [](vellum::events::Task task) -> bool {
            if (!task) return false;
            auto* heap_task = new vellum::events::Task(std::move(task));
            dispatch_async(dispatch_get_main_queue(), ^{
                std::unique_ptr<vellum::events::Task> owned(heap_task);
                if (*owned) (*owned)();
            });
            return true;
        },
        [] {
            return [NSThread isMainThread];
        },
    };
}

@interface VellumRootView : VellumCpuTouchView {
    NSArray<UIAccessibilityElement *>* _cachedAccessibilityElements;
}
@property (nonatomic, copy) void (^onResize)(float, float);
@end

@implementation VellumRootView

- (instancetype)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.backgroundColor = [UIColor blackColor];
        self.contentMode = UIViewContentModeRedraw;
        _cachedAccessibilityElements = nil;
        [self setupHoverIfAvailable];
    }
    return self;
}

- (void)drawRect:(CGRect)rect {
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];  // a callback may close the host, which lets go of this view
    CGContextRef ctx = UIGraphicsGetCurrentContext();
    if (!ctx) return;

    CGRect bounds = self.bounds;

    // Flip CG coordinates to match UIKit top-left origin
    CGContextSaveGState(ctx);
    CGContextTranslateCTM(ctx, 0, bounds.size.height);
    CGContextScaleCTM(ctx, 1.0, -1.0);

    vellum::canvas::CoreGraphicsCanvas canvas(ctx,
        static_cast<float>(bounds.size.width),
        static_cast<float>(bounds.size.height));

    canvas.set_fill_color(vellum::canvas::Color::rgba8(30, 30, 46));
    canvas.fill_rect(0, 0,
        static_cast<float>(bounds.size.width),
        static_cast<float>(bounds.size.height));

    if (self.rootView) {
        // Account for safe area insets on iOS
        UIEdgeInsets insets = self.safeAreaInsets;
        float sx = static_cast<float>(insets.left);
        float sy = static_cast<float>(insets.top);
        float sw = static_cast<float>(bounds.size.width - insets.left - insets.right);
        float sh = static_cast<float>(bounds.size.height - insets.top - insets.bottom);

        // Layout runs widget callbacks, and one may close the window, which clears rootView.
        self.rootView->set_bounds({sx, sy, sw, sh});
        if (self.rootView) self.rootView->layout_children();
        if (self.rootView) self.rootView->paint_all(canvas);
        if (self.rootView) vellum::view::View::paint_overlays(canvas, self.rootView);
    }

    CGContextRestoreGState(ctx);
}

- (void)safeAreaInsetsDidChange {
    [super safeAreaInsetsDidChange];
    [self setNeedsDisplay];
}

- (void)layoutSubviews {
    [[self retain] autorelease];  // a callback may close the window, which lets go of this view
    [super layoutSubviews];
    if (self.onResize) {
        CGRect bounds = self.bounds;
        self.onResize(static_cast<float>(bounds.size.width),
                      static_cast<float>(bounds.size.height));
    }
}

// ── iPadOS hover support (trackpad/mouse connected) ─────────────────────

- (void)setupHoverIfAvailable {
    if (@available(iOS 13.0, *)) {
        UIHoverGestureRecognizer *hover =
            [[[UIHoverGestureRecognizer alloc] initWithTarget:self action:@selector(handleHover:)] autorelease];
        [self addGestureRecognizer:hover];
    }
}

- (void)handleHover:(UIHoverGestureRecognizer *)recognizer API_AVAILABLE(ios(13.0)) {
    const vellum::view::EditorCallScope call;
    [[self retain] autorelease];  // a callback may close the host, which lets go of this view
    if (!self.rootView) return;
    CGPoint loc = [recognizer locationInView:self];
    vellum::view::Point pt = {static_cast<float>(loc.x), static_cast<float>(loc.y)};

    if (recognizer.state == UIGestureRecognizerStateChanged ||
        recognizer.state == UIGestureRecognizerStateBegan) {
        self.rootView->simulate_hover(pt);
    } else if (recognizer.state == UIGestureRecognizerStateEnded ||
               recognizer.state == UIGestureRecognizerStateCancelled) {
        self.rootView->simulate_hover({-1, -1});
    }
    [self setNeedsDisplay];
}

// ── UIAccessibilityContainer ────────────────────────────────────────────

- (BOOL)isAccessibilityElement {
    return NO;  // Container, not an element itself
}

- (NSArray *)accessibilityElements {
    if (!self.rootView) return @[];
    // Rebuild on each query — VoiceOver caches this per focus change
    _cachedAccessibilityElements = vellum::view::create_accessibility_elements(*self.rootView, self);
    return _cachedAccessibilityElements;
}

- (NSInteger)accessibilityElementCount {
    return [[self accessibilityElements] count];
}

- (id)accessibilityElementAtIndex:(NSInteger)index {
    NSArray* elements = [self accessibilityElements];
    if (index >= 0 && index < (NSInteger)elements.count) return elements[index];
    return nil;
}

- (NSInteger)indexOfAccessibilityElement:(id)element {
    return [[self accessibilityElements] indexOfObject:element];
}

@end

// ── IOSWindowHost ───────────────────────────────────────────────────────────

namespace vellum::view {

class IOSWindowHost : public WindowHost {
public:
    IOSWindowHost(View& root, const WindowOptions& options)
        : root_(root) {
        // On iOS, WindowHost is used for standalone apps.
        // The UIWindow is created here but shown in run_event_loop().
        (void)options; // width/height ignored — iOS windows are fullscreen
    }

    ~IOSWindowHost() override {
        if (host_liveness_)
            host_liveness_->store(false, std::memory_order_release);
        vellum::events::MainThreadDispatcher::unregister_backend(dispatcher_token_);
        @autoreleasepool {
            if (root_view_) {
                root_view_.onResize = nil;
                root_view_.rootView = nullptr;
                // This pool frees the view at once unless one of its methods is running: each
                // that can close the window keeps the view until it has returned.
                [root_view_ autorelease];
                root_view_ = nil;
            }
            if (window_) {
                [window_ setHidden:YES];
                window_.rootViewController = nil;
                [window_ autorelease];
                window_ = nil;
            }
        }
        root_.set_window_host(nullptr);
    }

    void show() override {
        // iOS windows are managed by the app lifecycle
    }

    void hide() override {
        // Not applicable on iOS
    }

    bool is_visible() const override {
        return window_ != nil && !window_.isHidden;
    }

    void repaint() override {
        @autoreleasepool {
            [root_view_ setNeedsDisplay];
        }
    }

    ContentSize get_content_size() const override {
        CGRect bounds = root_view_ ? root_view_.bounds : UIScreen.mainScreen.bounds;
        return {
            static_cast<uint32_t>(bounds.size.width > 0 ? bounds.size.width : 0),
            static_cast<uint32_t>(bounds.size.height > 0 ? bounds.size.height : 0),
        };
    }

    void set_close_callback(std::function<void()> cb) override {
        close_callback_ = std::move(cb);
    }

    void set_resize_callback(ResizeCallback cb) override {
        resize_callback_ = std::move(cb);
        if (root_view_) {
            auto alive_token = host_liveness_;
            auto* host = this;
            root_view_.onResize = ^(float w, float h) {
                if (!alive_token || !alive_token->load(std::memory_order_acquire))
                    return;
                const EditorCallScope call;
                if (const auto resized = host->resize_callback_) {
                    resized(
                        static_cast<uint32_t>(w > 0 ? w : 0),
                        static_cast<uint32_t>(h > 0 ? h : 0));
                }
            };
        }
    }

    void run_event_loop() override {
        @autoreleasepool {
            vellum::events::MainThreadDispatcher::unregister_backend(dispatcher_token_);
            dispatcher_token_ = 0;

            // Create a full-screen window
            UIWindowScene *scene = nil;
            for (UIScene *s in UIApplication.sharedApplication.connectedScenes) {
                if ([s isKindOfClass:[UIWindowScene class]]) {
                    scene = (UIWindowScene *)s;
                    break;
                }
            }

            if (scene) {
                window_ = [[UIWindow alloc] initWithWindowScene:scene];
            } else {
                window_ = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
            }

            root_view_ = [[VellumRootView alloc] initWithFrame:window_.bounds];
            root_view_.rootView = &root_;
            root_view_.translatesAutoresizingMaskIntoConstraints = NO;
            auto alive_token = host_liveness_;
            auto* host = this;
            root_view_.onResize = ^(float w, float h) {
                if (!alive_token || !alive_token->load(std::memory_order_acquire))
                    return;
                const EditorCallScope call;
                if (const auto resized = host->resize_callback_) {
                    resized(
                        static_cast<uint32_t>(w > 0 ? w : 0),
                        static_cast<uint32_t>(h > 0 ? h : 0));
                }
            };

            UIViewController *vc = [[[UIViewController alloc] init] autorelease];
            // The tree fills the safe area. Its root stays at 0,0 there, which overlays
            // and hit testing rely on.
            vc.view.backgroundColor = [UIColor colorWithRed:30 / 255.0 green:30 / 255.0 blue:46 / 255.0 alpha:1];
            [vc.view addSubview:root_view_];
            UILayoutGuide *safe = vc.view.safeAreaLayoutGuide;
            [NSLayoutConstraint activateConstraints:@[
                [root_view_.topAnchor constraintEqualToAnchor:safe.topAnchor],
                [root_view_.bottomAnchor constraintEqualToAnchor:safe.bottomAnchor],
                [root_view_.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor],
                [root_view_.trailingAnchor constraintEqualToAnchor:safe.trailingAnchor],
            ]];
            window_.rootViewController = vc;
            [window_ makeKeyAndVisible];
            dispatcher_token_ = vellum::events::MainThreadDispatcher::register_backend(
                make_uikit_main_thread_backend());

            // On iOS, the run loop is managed by UIApplicationMain.
            // This method returns immediately — the caller should not
            // expect blocking behavior on iOS.
        }
    }

private:
    // No FrameClock / HostFramePump here: this CPU host owns no CADisplayLink,
    // so it has nothing to pump. The GPU host (IOSGpuWindowHost) is the one that
    // drives a frame clock. Advancing animations on this host would need a frame
    // source first — see the iOS gap noted in docs/guides/animation.md.
    View& root_;
    UIWindow* window_ = nil;
    VellumRootView* root_view_ = nil;
    std::function<void()> close_callback_;
    ResizeCallback resize_callback_;
    std::shared_ptr<std::atomic<bool>> host_liveness_ =
        std::make_shared<std::atomic<bool>>(true);
    vellum::events::MainThreadDispatcher::Token dispatcher_token_ = 0;
};

// ── IOSGpuWindowHost (GPU rendering via Dawn/Skia Graphite) ─────────────

// Close the `namespace vellum::view {` opened around IOSWindowHost so the
// Skia / Dawn / runtime headers below resolve at the global ::vellum::*
// scope. When these includes live INSIDE the open namespace, everything
// is nested as `vellum::view::vellum::render::*`, which makes every later use
// of `render::GpuSurface` fail to resolve (it becomes
// `vellum::view::render::GpuSurface`, which does not exist). The bug only
// affects GPU-enabled iOS builds because CPU-only iOS builds never
// include these headers.
}  // namespace vellum::view

#ifdef VELLUM_HAS_SKIA
#include "ios_frame_request.hpp"
#include <vellum/render/gpu_loss.hpp>
#include <vellum/render/gpu_pass.hpp>
#include <vellum/render/gpu_start.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/render_loop.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/runtime/log.hpp>

namespace vellum::view {

// Forward decl for the display-link bridge.
class IOSGpuWindowHost;

}  // namespace vellum::view

// Metal-backed UIView — file-local class so we don't depend on the
// private VellumMetalView in metal_surface_ios.mm.
@interface VellumMetalWindowView : VellumTouchView
@property (nonatomic, copy) void (^onResize)(float, float);
@end

@implementation VellumMetalWindowView
+ (Class)layerClass { return [CAMetalLayer class]; }
- (CAMetalLayer *)metalLayer { return (CAMetalLayer *)self.layer; }
- (void)layoutSubviews {
    [[self retain] autorelease];  // a callback may close the window, which lets go of this view
    [super layoutSubviews];
    if (self.onResize) {
        CGRect bounds = self.bounds;
        self.onResize(static_cast<float>(bounds.size.width),
                      static_cast<float>(bounds.size.height));
    }
}
@end

// CADisplayLink target — relays the vsync tick to the C++ host.
@interface VellumIOSDisplayLinkTarget : NSObject
@property (nonatomic, assign) vellum::view::IOSGpuWindowHost* host;
- (void)tick:(CADisplayLink*)link;
@end

namespace vellum::view {

class IOSGpuWindowHost : public WindowHost {
public:
    IOSGpuWindowHost(View& root, const WindowOptions& options)
        : root_(root) {
        (void)options;
        // Parity with macOS: the iOS standalone window owns a FrameClock. It
        // previously owned none, so on iOS a standalone app pumped only gesture
        // recognizers — FrameClock subscribers, widget animations, and CSS
        // animation timelines never advanced at all.
        root_.set_frame_clock(&frame_clock_);
    }

    ~IOSGpuWindowHost() override {
        root_.set_frame_clock(nullptr);
        if (host_liveness_)
            host_liveness_->store(false, std::memory_order_release);
        vellum::events::MainThreadDispatcher::unregister_backend(dispatcher_token_);
        if (metal_view_) {
            // UIKit can keep the view and deliver a touch after this host is gone.
            metal_view_.onResize = nil;
            metal_view_.rootView = nullptr;
            metal_view_.pointTransform = nil;
            // Later, because a touch in the view may be what closes the window.
            [metal_view_ autorelease];
        }
        if (window_) {
            [window_ setHidden:YES];
            window_.rootViewController = nil;
            [window_ autorelease];
            window_ = nil;
        }
        if (display_link_target_)
            display_link_target_.host = nullptr;
        stop_display_link();
        release_gpu();
        root_.set_window_host(nullptr);
    }

    void show() override {
        gpu_loss_.reset();
        if (metal_view_ && !skia_surface_) gpu_start_.allow_retries(render::GpuStart::Clock::now());
        restart_frames(needs_repaint_, retry_);
    }
    void hide() override {}
    bool is_visible() const override { return window_ != nil && !window_.isHidden; }
    render::GpuSurface* gpu_surface() const override { return gpu_surface_.get(); }
    ContentSize get_content_size() const override {
        CGRect bounds = metal_view_ ? metal_view_.bounds : UIScreen.mainScreen.bounds;
        return {
            static_cast<uint32_t>(bounds.size.width > 0 ? bounds.size.width : 0),
            static_cast<uint32_t>(bounds.size.height > 0 ? bounds.size.height : 0),
        };
    }

    void repaint() override {
        needs_repaint_.store(true, std::memory_order_relaxed);
    }

    // Real backing scale for this device's screen. The base default returned a
    // hardcoded 1.0, so convert_to_logical/native was identity on EVERY Retina
    // iOS device (2x/3x) — a live coordinate bug. Prefer the window's own
    // UIScreen (correct on external displays / multi-scene) and fall back to the
    // main screen.
    float dpi_scale() const override {
        UIScreen* screen = window_ ? window_.screen : UIScreen.mainScreen;
        if (!screen) screen = UIScreen.mainScreen;
        return static_cast<float>(screen.scale);
    }

    // Fixed "design viewport": pin the root to (design_w x design_h) and letterbox
    // it into the window at paint time, exactly like the macOS GPU host. Mirrors
    // set_design_viewport there; the letterbox math is the shared, platform-neutral
    // WindowHost::compute_design_viewport_transform (unit-tested x-platform in
    // test_view_design_viewport.cpp). Pass (0,0) to disable.
    void set_design_viewport(float design_w, float design_h) override {
        design_viewport_w_ = design_w;
        design_viewport_h_ = design_h;
        needs_repaint_.store(true, std::memory_order_relaxed);
    }

    // Report the active design->window transform for embedded native children
    // (mirrors the paint-time letterbox), matching the macOS GPU host. Returns
    // false (identity) when no viewport is set.
    bool design_viewport_transform(float& sx, float& sy,
                                   float& tx, float& ty) const override {
        return design_transform(sx, sy, tx, ty);
    }

    /// Seed the pump's nominal (first-frame / wake) interval from the display's
    /// real refresh period. Called by the CADisplayLink target.
    void set_nominal_frame_dt(float dt) { frame_pump_.set_nominal_dt(dt); }

    /// `frame_time` is the CADisplayLink's targetTimestamp (when this frame is
    /// actually presented), in the CACurrentMediaTime timebase.
    void tick(double frame_time) {
        const EditorCallScope call;
        // vellum #1402 / #1387 (iOS parity with macOS) — pump JS rAF /
        // setTimeout / async-result queues each vsync. Without this,
        // requestAnimationFrame(cb) callbacks queue forever and only fire
        // when an unrelated touch event triggers a poll. Run the idle
        // callback first so any request_repaint it triggers arms
        // needs_repaint_ for the same vsync tick.
        const auto alive_token = host_liveness_;  // outlives a host that a callback destroys
        const auto closed = [&alive_token] {
            return !alive_token || !alive_token->load(std::memory_order_acquire);
        };
        if (const auto idle = idle_callback_) {
            idle();
            if (closed()) return;
        }
        // One measured dt to every consumer — the same contract the macOS hosts
        // use (host_frame_pump.hpp). This host used to advance nothing but the
        // gesture recognizers.
        const auto tick_result = begin_host_frame(
            &root_, frame_clock_, frame_pump_, frame_time,
            needs_repaint_.load(std::memory_order_relaxed));
        if (closed()) return;
        if (tick_result.should_render) {
            advance_host_frame(&root_, frame_clock_, tick_result.dt);
            if (closed()) return;
            needs_repaint_.store(true, std::memory_order_relaxed);
        }
        const auto now = render::FrameRetry::Clock::now();
        if (gpu_lost()) replace_lost_gpu(now);
        if (gpu_start_.take_due(now) && gpu_start_.attempt(now, [this] { return start_gpu(); }))
            restart_frames(needs_repaint_, retry_);
        const bool draw = take_frame_request(needs_repaint_, retry_, now);
        render::apply_display_rate_change((__bridge void*)display_link_,
                                          rate_boost_.on_vsync(draw));
        if (draw && gpu_surface_ && skia_surface_) {
            lay_out();
            if (closed()) return;
        }
        if (draw) settle_retry(retry_, render_frame(), now);
    }

    void set_close_callback(std::function<void()> cb) override {
        close_callback_ = std::move(cb);
    }

    void set_idle_callback(std::function<void()> cb) override {
        // vellum #1402 — wire the host's idle callback into the CADisplayLink
        // dispatch (see tick()). Without this override the base-class no-op
        // silently drops standalone's `scripted_ui->poll()`, so JS animation
        // queues never get a vsync-paced pump.
        idle_callback_ = std::move(cb);
    }

    void set_resize_callback(ResizeCallback cb) override {
        resize_callback_ = std::move(cb);
        if (metal_view_) {
            auto alive_token = host_liveness_;
            auto* host = this;
            metal_view_.onResize = ^(float w, float h) {
                if (!alive_token || !alive_token->load(std::memory_order_acquire))
                    return;
                host->handle_resize(w, h);
            };
        }
    }

    void run_event_loop() override {
        @autoreleasepool {
            vellum::events::MainThreadDispatcher::unregister_backend(dispatcher_token_);
            dispatcher_token_ = 0;

            UIWindowScene *scene = nil;
            for (UIScene *s in UIApplication.sharedApplication.connectedScenes) {
                if ([s isKindOfClass:[UIWindowScene class]]) {
                    scene = (UIWindowScene *)s;
                    break;
                }
            }

            if (scene) {
                window_ = [[UIWindow alloc] initWithWindowScene:scene];
            } else {
                window_ = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
            }

            // Create Metal-backed view
            metal_view_ = [[VellumMetalWindowView alloc] initWithFrame:window_.bounds];
            metal_view_.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
            auto alive_token = host_liveness_;
            auto* host = this;
            metal_view_.rootView = &root_;
            metal_view_.pointTransform = ^Point(Point point) {
                const CGSize size = host->metal_view_.bounds.size;
                return design_viewport_window_to_root(
                    point, static_cast<float>(size.width), static_cast<float>(size.height),
                    host->design_viewport_w_, host->design_viewport_h_);
            };
            metal_view_.onActive = ^{
                if (alive_token && alive_token->load(std::memory_order_acquire)) host->show();
            };
            metal_view_.onResize = ^(float w, float h) {
                if (!alive_token || !alive_token->load(std::memory_order_acquire))
                    return;
                host->handle_resize(w, h);
            };

            gpu_start_.attempt(render::GpuStart::Clock::now(), [this] { return start_gpu(); });

            UIViewController *vc = [[[UIViewController alloc] init] autorelease];
            vc.view = metal_view_;
            window_.rootViewController = vc;
            [window_ makeKeyAndVisible];

            dispatcher_token_ = vellum::events::MainThreadDispatcher::register_backend(
                make_uikit_main_thread_backend());
            start_display_link();
            restart_frames(needs_repaint_, retry_);

            runtime::log_info("iOS GPU: window host ready");
        }
    }

private:
    View& root_;
    FrameClock frame_clock_;
    // Measured-dt source, fed by the CADisplayLink's targetTimestamp.
    HostFramePump frame_pump_;
    UIWindow* window_ = nil;
    VellumMetalWindowView* metal_view_ = nil;
    std::unique_ptr<render::GpuSurface> gpu_surface_;
    std::unique_ptr<render::SkiaSurface> skia_surface_;
    std::function<void()> close_callback_;
    // vellum #1402 — idle callback wiring for iOS GPU host. tick() reads
    // and invokes on the main thread (CADisplayLink fires on main
    // run loop in NSRunLoopCommonModes), so no atomic is needed.
    std::function<void()> idle_callback_;
    std::atomic<bool> needs_repaint_{false};
    // Redraws a failed frame after a delay, a limited number of times.
    render::FrameRetry retry_;
    render::GpuStart gpu_start_;
    render::GpuDevice gpu_device_;  // gpu_surface_'s, to ask whether it was lost
    render::GpuLossRecovery gpu_loss_;
    // Requests the panel maximum frame rate while frames are drawn.
    render::DisplayRateBoost rate_boost_;
    std::shared_ptr<std::atomic<bool>> host_liveness_ =
        std::make_shared<std::atomic<bool>>(true);
    CADisplayLink* display_link_ = nil;
    VellumIOSDisplayLinkTarget* display_link_target_ = nil;
    ResizeCallback resize_callback_;
    vellum::events::MainThreadDispatcher::Token dispatcher_token_ = 0;
    float design_viewport_w_ = 0.0f;
    float design_viewport_h_ = 0.0f;

    // Compute the active design->window transform, delegating to the shared
    // header-only math so the host and its unit tests agree. Returns false
    // (identity) when no design viewport is set.
    bool design_transform(float& sx, float& sy, float& tx, float& ty) const {
        if (design_viewport_w_ <= 0.0f || design_viewport_h_ <= 0.0f) return false;
        CGSize logical = window_ ? window_.bounds.size
                                 : UIScreen.mainScreen.bounds.size;
        return WindowHost::compute_design_viewport_transform(
            static_cast<float>(logical.width), static_cast<float>(logical.height),
            design_viewport_w_, design_viewport_h_, sx, sy, tx, ty);
    }

    void start_display_link() {
        if (display_link_) return;
        frame_pump_.suspend();  // (re)start is a resume, not a multi-second frame
        @autoreleasepool {
            display_link_target_ = [[VellumIOSDisplayLinkTarget alloc] init];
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
            [display_link_target_ autorelease];  // its tick may be running
            display_link_target_ = nil;
        }
    }

    // Creates the surfaces at the view's present size. False leaves neither.
    bool start_gpu() {
        const CGSize bounds = metal_view_.bounds.size;
        const CGFloat scale = UIScreen.mainScreen.scale;
        gpu_surface_ = render::GpuSurface::create_dawn();
        if (!gpu_surface_) {
            runtime::log_error("iOS GPU: GpuSurface::create_dawn() returned null");
            return false;
        }
        // GpuSurface takes physical pixels, SkiaSurface the logical size and the scale.
        render::GpuSurface::Config gpu_config{};
        gpu_config.width = static_cast<uint32_t>(bounds.width * scale);
        gpu_config.height = static_cast<uint32_t>(bounds.height * scale);
        gpu_config.native_surface_handle = (__bridge void*)[metal_view_ metalLayer];
        if (gpu_surface_->initialize(gpu_config)) {
            render::SkiaSurface::Config skia_config{};
            skia_config.width = static_cast<uint32_t>(bounds.width);
            skia_config.height = static_cast<uint32_t>(bounds.height);
            skia_config.scale_factor = static_cast<float>(scale);
            skia_surface_ = render::SkiaSurface::create(*gpu_surface_, skia_config);
            if (skia_surface_ && skia_surface_->is_available() && watch_gpu()) return true;
            runtime::log_error("iOS GPU: Skia could not draw on the surface");
        } else {
            runtime::log_error("iOS GPU: GpuSurface init failed");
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

    // The layer takes one surface at a time, so the old one goes first.
    void replace_lost_gpu(render::GpuStart::Clock::time_point now) {
        release_gpu();
        if (!gpu_loss_.may_restart()) {
            runtime::log_error("iOS GPU: lost again and again; the window tries once more when "
                               "the app becomes active");
            return;
        }
        runtime::log_warn("iOS GPU: lost, starting it again");
        if (gpu_start_.attempt(now, [this] { return start_gpu(); }))
            restart_frames(needs_repaint_, retry_);
    }

    // Runs widget callbacks, and one may destroy this host. So it comes before the frame.
    void lay_out() {
        const auto alive_token = host_liveness_;
        // Keep bounds aligned with logical window size, not the
        // pixel-scaled GPU surface. paint_all() handles content scale.
        const CGSize logical = window_.bounds.size;
        float sx, sy, tx, ty;
        if (design_transform(sx, sy, tx, ty))
            root_.set_bounds({0, 0, design_viewport_w_, design_viewport_h_});
        else
            root_.set_bounds({0, 0, static_cast<float>(logical.width), static_cast<float>(logical.height)});
        if (alive_token->load(std::memory_order_acquire)) root_.layout_children();
    }

    render::FrameOutcome render_frame() {
        if (!gpu_surface_ || !skia_surface_) return render::FrameOutcome::failed;
        if (!gpu_surface_->begin_frame()) return render::FrameOutcome::failed;

        auto* canvas = skia_surface_->begin_frame();
        if (canvas) {
            CGSize logical = window_.bounds.size;
            const float win_w = static_cast<float>(logical.width);
            const float win_h = static_cast<float>(logical.height);

            // Design viewport: pin the root to design size and letterbox it into
            // the window (aspect-correct scale + centered translate), mirroring
            // the macOS GPU host's paint_scene. The letterbox fill covers the
            // whole window first so the bars match the design background.
            float sx, sy, tx, ty;
            const bool has_viewport = design_transform(sx, sy, tx, ty);

            canvas->set_fill_color(canvas::Color::rgba8(30, 30, 46));
            canvas->fill_rect(0, 0, win_w, win_h);

            if (has_viewport) {
                const int saved = canvas->save_count();
                canvas->save();
                canvas->translate(tx, ty);
                canvas->scale(sx, sy);
                root_.paint_all(*canvas);
                View::paint_overlays(*canvas, &root_);
                canvas->restore_to_count(saved);
            } else {
                root_.paint_all(*canvas);
                View::paint_overlays(*canvas, &root_);
            }
        }

        const auto submitted =
            canvas ? skia_surface_->end_frame() : skia_surface_->last_frame_outcome();
        const auto outcome = skia_surface_->present_frame(*gpu_surface_, submitted);
        // Dawn takes work for a lost GPU without an error, and shows nothing.
        if (gpu_lost()) return render::FrameOutcome::failed;
        // A rejected frame shows nothing either, so the tries for a lost GPU stay used.
        if (render::frame_reached_output(outcome)) gpu_loss_.frame_shown();
        return outcome;
    }

    void handle_resize(float width, float height) {
        const EditorCallScope call;
        const CGFloat scale = UIScreen.mainScreen.scale;
        const uint32_t logical_w = static_cast<uint32_t>(width > 0 ? width : 0);
        const uint32_t logical_h = static_cast<uint32_t>(height > 0 ? height : 0);
        const uint32_t phys_w = static_cast<uint32_t>((width > 0 ? width : 0) * scale);
        const uint32_t phys_h = static_cast<uint32_t>((height > 0 ? height : 0) * scale);

        if (gpu_surface_) {
            gpu_surface_->resize(phys_w, phys_h);
        }
        if (skia_surface_) {
            skia_surface_->resize(logical_w, logical_h, static_cast<float>(scale));
        }
        if (const auto resized = resize_callback_) {
            auto alive_token = host_liveness_;
            resized(logical_w, logical_h);
            if (!alive_token || !alive_token->load(std::memory_order_acquire))
                return;
        }
        restart_frames(needs_repaint_, retry_);
    }
};

}  // namespace vellum::view

@implementation VellumIOSDisplayLinkTarget
- (void)tick:(CADisplayLink*)link {
    if (!_host) return;
    // targetTimestamp = when this frame will be on screen; duration = this
    // display's nominal frame period (1/120 on ProMotion). Feeding a hardcoded
    // 1/60 here is what made every animation run at double speed on those
    // displays.
    if (link.duration > 0) _host->set_nominal_frame_dt(static_cast<float>(link.duration));
    const double frame_time = link.targetTimestamp > 0 ? link.targetTimestamp
                                                       : CACurrentMediaTime();
    _host->tick(frame_time);
}
@end

#endif // VELLUM_HAS_SKIA

namespace vellum::view {

std::unique_ptr<WindowHost> WindowHost::create(View& root, const WindowOptions& options) {
#ifdef VELLUM_HAS_SKIA
    if (options.use_gpu) {
        auto host = std::make_unique<IOSGpuWindowHost>(root, options);
        root.set_window_host(host.get());
        return host;
    }
#endif
    auto host = std::make_unique<IOSWindowHost>(root, options);
    root.set_window_host(host.get());
    return host;
}

} // namespace vellum::view

#endif // TARGET_OS_IOS
