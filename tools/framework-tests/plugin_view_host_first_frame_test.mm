// The first frame a plug-in editor shows on macOS goes out with the Core
// Animation transaction that parents its view.
//
// An ordinary Metal present lands when the GPU finishes, asynchronously, while
// the view's insertion reaches the window server with the next transaction
// commit. A host whose window is already on screen (VST3 attached(), CLAP
// set_parent(), AU v3) can composite that commit first and show the layer's
// backing colour for a vsync. The host presents the first frame after attach,
// and a resize before any ordinary frame, with the transaction instead. These
// tests watch the layer's presentsWithTransaction flag around each present.
// Windows that stand for a shown host window are ordered in at (-30000, -30000),
// off every screen; the others are never ordered in.
//
// timing-stress-exempt: the clock times an attach for the log and bounds a wait
// for the window server; no check depends on how long anything took.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#include <objc/runtime.h>

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <dlfcn.h>
#include <memory>
#include <string>
#include <thread>
#include <vector>

// Records every value the layer's presentsWithTransaction takes.
@interface VellumFirstFrameFlagObserver : NSObject
@property(nonatomic) std::vector<bool>* values;
@end

@implementation VellumFirstFrameFlagObserver
- (void)observeValueForKeyPath:(NSString*)keyPath
                      ofObject:(id)object
                        change:(NSDictionary*)change
                       context:(void*)context {
    (void)keyPath;
    (void)object;
    (void)context;
    if (self.values != nullptr)
        self.values->push_back([change[NSKeyValueChangeNewKey] boolValue]);
}
@end

namespace {

using namespace vellum::view;

class CountingRoot : public View {
  public:
    int paints = 0;
    void paint(vellum::canvas::Canvas&) override { ++paints; }
};

// Watches one host's layer for the duration of a test.
struct FlagWatch {
    CAMetalLayer* layer = nil;
    VellumFirstFrameFlagObserver* observer = nil;
    std::vector<bool> values;

    explicit FlagWatch(NSView* view) {
        layer = (CAMetalLayer*)view.layer;
        observer = [[VellumFirstFrameFlagObserver alloc] init];
        observer.values = &values;
        [layer addObserver:observer
                forKeyPath:@"presentsWithTransaction"
                   options:NSKeyValueObservingOptionNew
                   context:nullptr];
    }
    ~FlagWatch() {
        [layer removeObserver:observer forKeyPath:@"presentsWithTransaction"];
        observer.values = nullptr;
    }
    // True when the last present was made with the flag set and the flag was
    // cleared afterwards.
    bool presented_with_transaction_since(std::size_t mark) const {
        bool set = false;
        for (std::size_t i = mark; i < values.size(); ++i)
            set = set || values[i];
        return set && !layer.presentsWithTransaction;
    }
};

std::unique_ptr<PluginViewHost> make_host(View& root) {
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    return PluginViewHost::create(root, options);
}

NSWindow* window_not_shown() {
    // Never ordered in.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 120, 80)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    return window;
}

// A window on screen, as a VST3 or CLAP host's is when it attaches the editor,
// ordered in at (-30000, -30000), off every screen.
NSWindow* shown_window() {
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(-30000, -30000, 120, 80)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    window.animationBehavior = NSWindowAnimationBehaviorNone;
    [window orderFrontRegardless];
    CHECK(window.visible);
    return window;
}

// A repaint request queues one frame on the main queue; this runs it.
// A repaint asked for less than half a refresh after a frame waits for the
// next refresh, so this runs the loop for three refreshes' worth of time, not
// a number of turns.
void run_queued_frame() {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:0.05];
    while ([end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

bool has_gpu(PluginViewHost* host) {
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    return host != nullptr && host->gpu_surface() != nullptr;
}

FRAMEWORK_TEST(attach_presents_the_first_frame_with_the_transaction) {
    CountingRoot root;
    auto host = make_host(root);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = shown_window();
    NSView* view = (__bridge NSView*)host->native_handle();
    FlagWatch watch(view);
    const auto frames = host->presented_frame_count();
    const int paints = root.paints;

    const auto started = std::chrono::steady_clock::now();
    host->attach_to_parent((__bridge void*)window.contentView);
    std::printf("attach took %.2f ms, %d paint(s)\n",
                std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() -
                                                          started)
                    .count(),
                root.paints - paints);
    // Painted and presented inside attach, with the transaction.
    CHECK(root.paints > paints);
    CHECK(host->presented_frame_count() > frames);
    CHECK(watch.presented_with_transaction_since(0));

    // An ordinary repaint afterwards is an ordinary present.
    const auto mark = watch.values.size();
    const int before_repaint = root.paints;
    host->repaint();
    // Asked for right after attach's frame, the repaint waits for the next
    // refresh: wait for it, then make sure no second one follows.
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:0.5];
    while (root.paints < before_repaint + 1 && [end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
    run_queued_frame();
    CHECK(root.paints == before_repaint + 1);
    CHECK(watch.values.size() == mark);
    host->detach();
    [window close];
}

// An AU host puts the editor in its window before it shows the window. A
// present made with the transaction into a window not yet shown can be lost,
// so the window would appear blank or show an older frame; the open frames go
// out as ordinary presents there, and with the transaction once it is shown.
FRAMEWORK_TEST(a_window_not_yet_shown_gets_ordinary_open_frames) {
    CountingRoot root;
    auto host = make_host(root);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = window_not_shown();
    NSView* view = (__bridge NSView*)host->native_handle();
    FlagWatch watch(view);
    const auto frames = host->presented_frame_count();
    host->attach_to_parent((__bridge void*)window.contentView);
    host->set_size(100, 60);
    CHECK(host->presented_frame_count() >= frames + 2);
    CHECK(std::none_of(watch.values.begin(), watch.values.end(), [](bool v) { return v; }));

    // The same editor attached into a window on screen: with the transaction.
    host->detach();
    NSWindow* shown = shown_window();
    const auto mark = watch.values.size();
    host->attach_to_parent((__bridge void*)shown.contentView);
    CHECK(watch.presented_with_transaction_since(mark));
    host->detach();
    [shown close];
    [window close];
}

FRAMEWORK_TEST(a_resize_before_any_ordinary_frame_is_presented_with_the_transaction) {
    CountingRoot root;
    auto host = make_host(root);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = shown_window();
    NSView* view = (__bridge NSView*)host->native_handle();
    FlagWatch watch(view);
    host->attach_to_parent((__bridge void*)window.contentView);

    // A host that sizes the editor right after opening it: each new size goes
    // out with the transaction that carries the new geometry.
    std::size_t mark = watch.values.size();
    host->set_size(100, 60);
    CHECK(watch.presented_with_transaction_since(mark));
    mark = watch.values.size();
    host->set_size(90, 50);
    CHECK(watch.presented_with_transaction_since(mark));

    // Once an ordinary frame has gone out, a resize is ordinary too: a live
    // resize does not wait on the GPU at every step.
    host->repaint();
    run_queued_frame();
    mark = watch.values.size();
    host->set_size(80, 40);
    CHECK(watch.values.size() == mark);
    host->detach();
    [window close];
}

FRAMEWORK_TEST(open_frames_do_not_depend_on_a_synchronous_display) {
    // The host must present its open and resize frames inside its own calls,
    // not by asking AppKit for a display that may run after they return.
    // With the view's synchronous repaint hook removed, a setNeedsDisplay
    // request paints nothing, so only a frame the host paints itself counts.
    CountingRoot root;
    auto host = make_host(root);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = shown_window();
    NSView* view = (__bridge NSView*)host->native_handle();
    [view setValue:nil forKey:@"repaintBlock"];
    FlagWatch watch(view);
    int paints = root.paints;
    host->attach_to_parent((__bridge void*)window.contentView);
    CHECK(root.paints == paints + 1);
    CHECK(watch.presented_with_transaction_since(0));
    const auto mark = watch.values.size();
    paints = root.paints;
    host->set_size(100, 60);
    CHECK(root.paints == paints + 1);
    CHECK(watch.presented_with_transaction_since(mark));
    host->detach();
    [window close];
}

FRAMEWORK_TEST(a_resize_after_the_open_settles_is_ordinary_without_a_repaint) {
    // An editor that never repaints on its own: once the open has settled, a
    // live resize must not wait on the GPU at every step.
    CountingRoot root;
    auto host = make_host(root);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = shown_window();
    NSView* view = (__bridge NSView*)host->native_handle();
    FlagWatch watch(view);
    host->attach_to_parent((__bridge void*)window.contentView);
    std::this_thread::sleep_for(std::chrono::milliseconds(1100));
    const auto mark = watch.values.size();
    const int paints = root.paints;
    host->set_size(100, 60);
    CHECK(root.paints > paints);
    CHECK(watch.values.size() == mark);
    host->detach();
    [window close];
}

FRAMEWORK_TEST(present_first_frame_is_transactional_until_an_ordinary_frame) {
    CountingRoot root;
    auto host = make_host(root);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = shown_window();
    NSView* view = (__bridge NSView*)host->native_handle();
    FlagWatch watch(view);
    host->attach_to_parent((__bridge void*)window.contentView);

    // An editor that changes its tree as it opens presents again; that frame
    // also goes out with the transaction.
    std::size_t mark = watch.values.size();
    CHECK(host->present_first_frame());
    CHECK(watch.presented_with_transaction_since(mark));

    host->repaint();
    run_queued_frame();
    mark = watch.values.size();
    CHECK(host->present_first_frame());
    CHECK(watch.values.size() == mark);

    // A new parent composites the layer from scratch: its first frame goes
    // out with the transaction again.
    host->detach();
    NSWindow* second = shown_window();
    mark = watch.values.size();
    host->attach_to_parent((__bridge void*)second.contentView);
    CHECK(watch.presented_with_transaction_since(mark));
    host->detach();
    [second close];
    [window close];
}

// ── Backing scale of the first frame ─────────────────────────────────────────
//
// Every frame an editor presents while it is in a window is at that window's
// backing scale. An AU editor is built, sized and asked for its first frame
// before the host puts it in a window; that frame takes the main screen's scale
// and is composited nowhere. The window here reports a backing scale other than
// the main screen's, so a frame sized from the screen is caught on any machine.
// Every drawable taken from the editor's layer is recorded with its texture
// size.

struct DrawableSize {
    const void* layer;
    std::size_t width, height;
};
std::vector<DrawableSize> g_drawables;
IMP g_next_drawable = nullptr;

id recording_next_drawable(id self, SEL selector) {
    id drawable = reinterpret_cast<id (*)(id, SEL)>(g_next_drawable)(self, selector);
    if (drawable != nil) {
        id<MTLTexture> texture = [(id<CAMetalDrawable>)drawable texture];
        g_drawables.push_back({(__bridge const void*)self, texture.width, texture.height});
    }
    return drawable;
}

// The sizes of the drawables `view`'s layer handed out since the log began.
struct DrawableLog {
    const void* layer;
    std::size_t start;
    explicit DrawableLog(NSView* view)
        : layer((__bridge const void*)view.layer), start(g_drawables.size()) {
        if (g_next_drawable == nullptr) {
            Method m = class_getInstanceMethod([CAMetalLayer class], @selector(nextDrawable));
            g_next_drawable = method_setImplementation(m, (IMP)recording_next_drawable);
        }
    }
    std::vector<DrawableSize> sizes() const {
        std::vector<DrawableSize> out;
        for (std::size_t i = start; i < g_drawables.size(); ++i)
            if (g_drawables[i].layer == layer)
                out.push_back(g_drawables[i]);
        return out;
    }
};

// A scale no frame sized from the main screen can match.
CGFloat window_scale() {
    return [NSScreen mainScreen].backingScaleFactor >= 2.0 ? 3.0 : 2.0;
}

} // namespace

@interface VellumScaledTestWindow : NSWindow
@property(nonatomic) CGFloat testScale;
@end

@implementation VellumScaledTestWindow
- (CGFloat)backingScaleFactor {
    return self.testScale;
}
@end

namespace {

NSWindow* scaled_window(CGFloat scale) {
    // Never ordered in: nothing reaches the screen.
    VellumScaledTestWindow* window =
        [[VellumScaledTestWindow alloc] initWithContentRect:NSMakeRect(0, 0, 120, 80)
                                                  styleMask:NSWindowStyleMaskBorderless
                                                    backing:NSBackingStoreBuffered
                                                      defer:NO];
    window.testScale = scale;
    window.releasedWhenClosed = NO;
    return window;
}

bool all_at(const std::vector<DrawableSize>& sizes, std::size_t w, std::size_t h) {
    bool ok = !sizes.empty();
    for (const auto& s : sizes) {
        std::printf("  drawable %zux%zu\n", s.width, s.height);
        ok = ok && s.width == w && s.height == h;
    }
    return ok;
}

FRAMEWORK_TEST(an_editor_that_joins_its_window_late_presents_at_its_scale_there) {
    const CGFloat scale = window_scale();
    // Each open is a new editor, as an AU host's reopen is.
    for (int open = 0; open < 3; ++open) {
        CountingRoot root;
        auto host = make_host(root);
        if (!has_gpu(host.get()))
            return;
        NSView* view = (__bridge NSView*)host->native_handle();
        const DrawableLog log(view);

        // The AU view factory: content first, then the size, then the view
        // goes back to the host, which has no window for it yet.
        host->present_first_frame();
        [view setFrame:NSMakeRect(0, 0, 120, 80)];
        host->set_size(120, 80);

        NSWindow* window = scaled_window(scale);
        CHECK(window.backingScaleFactor == scale); // control: the window reports the scale
        const std::size_t joined = log.sizes().size();
        [window.contentView addSubview:view];
        host->repaint();
        run_queued_frame();
        const auto sizes = log.sizes();
        const std::vector<DrawableSize> in_window(sizes.begin() + std::ptrdiff_t(joined),
                                                  sizes.end());
        CHECK(all_at(in_window, std::size_t(120 * scale), std::size_t(80 * scale)));

        [view removeFromSuperview];
        host.reset();
        [window close];
    }
}

FRAMEWORK_TEST(an_editor_attached_into_a_window_first_presents_at_the_window_scale) {
    const CGFloat scale = window_scale();
    CountingRoot root;
    auto host = make_host(root);
    if (!has_gpu(host.get()))
        return;
    NSView* view = (__bridge NSView*)host->native_handle();
    const DrawableLog log(view);
    NSWindow* window = scaled_window(scale);
    CHECK(window.backingScaleFactor == scale);
    host->attach_to_parent((__bridge void*)window.contentView);
    host->set_size(100, 60);
    host->repaint();
    run_queued_frame();
    const auto sizes = log.sizes();
    CHECK(sizes.size() >= 2);
    if (!sizes.empty()) {
        CHECK(sizes.front().width == std::size_t(120 * scale));
        CHECK(sizes.front().height == std::size_t(80 * scale));
        CHECK(sizes.back().width == std::size_t(100 * scale));
        CHECK(sizes.back().height == std::size_t(60 * scale));
    }
    host->detach();
    host.reset();
    [window close];
}

// ── Drawables an editor open takes ───────────────────────────────────────────
//
// A plug-in editor open takes one drawable before its first visible present,
// in the order each format's host opens it. Every drawable counts, whether or
// not its present reaches output.

class OpeningRoot : public View {
  public:
    bool opened = false;
    int paints = 0, opened_paints = 0;
    void paint(vellum::canvas::Canvas&) override {
        ++paints;
        if (opened)
            ++opened_paints;
    }
};

std::unique_ptr<PluginViewHost> make_host(View& root, bool caller_presents) {
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    options.background_rgb = 0x05070A;
    options.caller_presents_first_frame = caller_presents;
    return PluginViewHost::create(root, options);
}

// The AU v2 order: the view factory attaches the editor into its own container,
// which is in no window, opens it and asks for its first frame; the host then
// puts the container in its window, and the container passes the window's
// backing scale on as a set_size() of the same size.
void au_open_takes_one_drawable(CGFloat scale, bool container_sets_size = true) {
    OpeningRoot root;
    auto host = make_host(root, false);
    if (!has_gpu(host.get()))
        return;
    NSView* view = (__bridge NSView*)host->native_handle();
    const DrawableLog log(view);
    NSView* container = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 120, 80)];
    host->attach_to_parent((__bridge void*)container);
    root.opened = true;
    host->present_first_frame();
    NSWindow* window = scaled_window(scale);
    CHECK(window.backingScaleFactor == scale); // control: the window reports the scale
    [window.contentView addSubview:container];
    if (container_sets_size)
        host->set_size(120, 80);
    const auto sizes = log.sizes();
    std::printf("AU open at %.0fx: %zu drawable(s)\n", scale, sizes.size());
    CHECK(sizes.size() == 1);
    CHECK(all_at(sizes, std::size_t(120 * scale), std::size_t(80 * scale)));
    // The frame the window got is the opened editor.
    CHECK(root.opened_paints >= 1);
    CHECK(host->presented_frame_count() >= 1);
    [container removeFromSuperview];
    host.reset();
    [window close];
}

FRAMEWORK_TEST(an_au_open_takes_one_drawable_at_the_window_scale) {
    au_open_takes_one_drawable(window_scale());
}

// A window at the scale the layer already has, and a container that passes
// nothing on: joining the window still presents the frame, once, before the
// move returns.
FRAMEWORK_TEST(an_au_open_into_a_window_at_the_screen_scale_still_presents) {
    au_open_takes_one_drawable([NSScreen mainScreen].backingScaleFactor);
    au_open_takes_one_drawable([NSScreen mainScreen].backingScaleFactor, false);
}

// A host whose view was never parented still paints when asked: a caller that
// renders an editor it never shows (a test, a capture) gets its frame.
FRAMEWORK_TEST(an_unparented_host_still_presents_its_first_frame) {
    OpeningRoot root;
    auto host = make_host(root, false);
    if (!has_gpu(host.get()))
        return;
    NSView* view = (__bridge NSView*)host->native_handle();
    const DrawableLog log(view);
    CHECK(host->present_first_frame());
    CHECK(log.sizes().size() == 1);
    CHECK(root.paints == 1);
}

// The CLAP and VST3 order: the editor is attached into the host's window (not
// yet shown on a first open, shown on a reopen), opened, and its first frame
// presented by the caller.
void caller_presented_open_takes_one_drawable(NSWindow* window, bool shown) {
    OpeningRoot root;
    auto host = make_host(root, true);
    if (!has_gpu(host.get()))
        return;
    NSView* view = (__bridge NSView*)host->native_handle();
    const DrawableLog log(view);
    FlagWatch watch(view);
    host->attach_to_parent((__bridge void*)window.contentView);
    CHECK(host->is_attached());
    root.opened = true;
    CHECK(host->present_first_frame());
    const auto sizes = log.sizes();
    std::printf("caller-presented open (%s window): %zu drawable(s)\n",
                shown ? "shown" : "hidden", sizes.size());
    CHECK(sizes.size() == 1);
    CHECK(root.paints == 1);
    CHECK(root.opened_paints == 1);
    if (shown)
        CHECK(watch.presented_with_transaction_since(0));
    // The attach's fallback frame does not follow the one the caller presented.
    run_queued_frame();
    CHECK(log.sizes().size() == 1);
    host->detach();
}

FRAMEWORK_TEST(a_caller_presented_open_takes_one_drawable) {
    NSWindow* hidden = window_not_shown();
    caller_presented_open_takes_one_drawable(hidden, false);
    [hidden close];
    NSWindow* shown = shown_window();
    caller_presented_open_takes_one_drawable(shown, true);
    [shown close];
}

// A CLAP or VST3 host may size the editor before it parents it. That size is
// laid out for the open frame; it paints nothing of its own.
FRAMEWORK_TEST(a_size_before_the_parent_paints_nothing) {
    OpeningRoot root;
    auto host = make_host(root, true);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = window_not_shown();
    NSView* view = (__bridge NSView*)host->native_handle();
    const DrawableLog log(view);
    host->set_size(100, 60);
    CHECK(log.sizes().empty());
    host->attach_to_parent((__bridge void*)window.contentView);
    root.opened = true;
    CHECK(host->present_first_frame());
    const auto sizes = log.sizes();
    std::printf("sized-then-attached open: %zu drawable(s)\n", sizes.size());
    CHECK(sizes.size() == 1);
    CHECK(root.opened_paints == 1);
    if (!sizes.empty()) {
        const CGFloat scale = window.backingScaleFactor;
        CHECK(sizes.front().width == std::size_t(100 * scale));
        CHECK(sizes.front().height == std::size_t(60 * scale));
    }
    host->detach();
    [window close];
}

// A caller that never presents the open frame still gets one from the run loop.
FRAMEWORK_TEST(a_caller_presented_open_falls_back_to_a_queued_frame) {
    OpeningRoot root;
    auto host = make_host(root, true);
    if (!has_gpu(host.get()))
        return;
    NSWindow* window = window_not_shown();
    NSView* view = (__bridge NSView*)host->native_handle();
    const DrawableLog log(view);
    host->attach_to_parent((__bridge void*)window.contentView);
    CHECK(log.sizes().empty());
    run_queued_frame();
    CHECK(log.sizes().size() == 1);
    CHECK(host->presented_frame_count() == 1);
    host->detach();
    [window close];
}

// ── What the window server composites ────────────────────────────────────────
//
// Opt-in (VELLUM_TEST_COMPOSITE=1): it orders a borderless magenta window in at
// (-30000, -30000), off every screen, attaches the editor into it the way a
// host with its window already shown does, and reads the window server's
// composite back every 2 ms for 250 ms per open. An image mostly in the
// declared background is the flash. It needs a window server session.

class SolidRoot : public View {
  public:
    void paint(vellum::canvas::Canvas& c) override {
        // Enough draw calls that the GPU work is not trivially short.
        for (int i = 0; i < 400; ++i) {
            c.set_fill_color(vellum::canvas::Color::hex(0x00C000 + (i & 1)));
            c.fill_rect(float(i % 20) * 12.0f, float(i / 20) * 8.0f, 12.0f, 8.0f);
        }
    }
};

bool near_rgb(const std::uint8_t* p, std::uint32_t rgb) {
    auto near = [](int a, int b) { return std::abs(a - b) <= 2; };
    return near(p[0], int((rgb >> 16) & 0xff)) && near(p[1], int((rgb >> 8) & 0xff)) &&
           near(p[2], int(rgb & 0xff));
}

struct Composite {
    double magenta = 0, background = 0, content = 0;
};

bool composite_of(NSWindow* window, Composite& out) {
    typedef CGImageRef (*WindowImageFn)(CGRect, CGWindowListOption, CGWindowID,
                                        CGWindowImageOption);
    static auto fn = (WindowImageFn)dlsym(RTLD_DEFAULT, "CGWindowListCreateImage");
    if (!fn)
        return false;
    CGImageRef img =
        fn(CGRectNull, kCGWindowListOptionIncludingWindow, (CGWindowID)window.windowNumber,
           kCGWindowImageBoundsIgnoreFraming | kCGWindowImageNominalResolution);
    if (!img)
        return false;
    const size_t w = CGImageGetWidth(img), h = CGImageGetHeight(img);
    std::vector<std::uint8_t> px(w * h * 4);
    CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef ctx = CGBitmapContextCreate(px.data(), w, h, 8, w * 4, cs,
                                             kCGImageAlphaPremultipliedLast);
    CGContextDrawImage(ctx, CGRectMake(0, 0, w, h), img);
    CGContextRelease(ctx);
    CGColorSpaceRelease(cs);
    CGImageRelease(img);
    if (w == 0 || h == 0)
        return false;
    size_t m = 0, b = 0, c = 0;
    for (size_t i = 0; i + 3 < px.size(); i += 4) {
        if (near_rgb(&px[i], 0xFF00FF))
            ++m;
        else if (near_rgb(&px[i], 0x05070A))
            ++b;
        else if (px[i + 1] > 150 && px[i] < 60)
            ++c;
    }
    const double n = double(w * h);
    out = {m / n, b / n, c / n};
    return true;
}

void spin_main(double seconds) {
    [[NSRunLoop mainRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:seconds]];
}

FRAMEWORK_TEST(an_in_window_attach_composites_the_frame_not_the_backing_colour) {
    const char* opt_in = std::getenv("VELLUM_TEST_COMPOSITE");
    if (opt_in == nullptr || std::string(opt_in) != "1")
        return;
    [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
    int opens = 20;
    if (const char* n = std::getenv("VELLUM_TEST_COMPOSITE_OPENS"))
        opens = std::max(1, std::min(200, std::atoi(n)));
    int measured = 0, opens_with_background = 0, background_images = 0, content_images = 0;
    for (int i = 0; i < opens; ++i) {
        SolidRoot root;
        PluginViewHost::Options options;
        options.size = {240, 160};
        options.use_gpu = true;
        options.background_rgb = 0x05070A;
        auto host = PluginViewHost::create(root, options);
        if (!has_gpu(host.get()))
            return;
        NSWindow* window =
            [[NSWindow alloc] initWithContentRect:NSMakeRect(-30000, -30000, 240, 160)
                                        styleMask:NSWindowStyleMaskBorderless
                                          backing:NSBackingStoreBuffered
                                            defer:NO];
        window.releasedWhenClosed = NO;
        window.animationBehavior = NSWindowAnimationBehaviorNone;
        window.backgroundColor = [NSColor colorWithSRGBRed:1 green:0 blue:1 alpha:1];
        [window orderFrontRegardless];
        Composite before;
        const auto shown = std::chrono::steady_clock::now();
        while ((!composite_of(window, before) || before.magenta < 0.99) &&
               std::chrono::steady_clock::now() - shown < std::chrono::seconds(2))
            spin_main(0.01);
        if (before.magenta < 0.99) {
            [window orderOut:nil];
            [window close];
            std::printf("COMPOSITE skipped: no window server composite in this session\n");
            return;
        }
        host->attach_to_parent((__bridge void*)window.contentView);
        ++measured;
        int here = 0;
        const auto start = std::chrono::steady_clock::now();
        while (std::chrono::steady_clock::now() - start < std::chrono::milliseconds(250)) {
            Composite c;
            if (composite_of(window, c)) {
                if (c.background > 0.5)
                    ++here;
                if (c.content > 0.5)
                    ++content_images;
            }
            spin_main(0.002);
        }
        background_images += here;
        opens_with_background += here > 0 ? 1 : 0;
        host->detach();
        host.reset();
        [window orderOut:nil];
        [window close];
    }
    std::printf("COMPOSITE vellum opens=%d opens_with_background=%d background_images=%d "
                "content_images=%d\n",
                measured, opens_with_background, background_images, content_images);
    CHECK(content_images >= measured);
    CHECK(background_images == 0);
}

} // namespace

int main(int argc, char** argv) {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        [NSApplication sharedApplication];
        // Windows are ordered in off screen; the test takes no Dock icon or
        // activation.
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        return framework_test::run_all(argc, argv);
    }
}
