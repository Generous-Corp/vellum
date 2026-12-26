// A closed plug-in editor releases its view and the view's CAMetalLayer.
//
// The macOS host sources compile without ARC. An NSView whose -dealloc skips
// [super dealloc], or a host that never releases the view it allocated, keeps
// the view, its CAMetalLayer and the layer's drawables alive after the editor
// closes, so every reopen adds one more.
//
// The layer checks run offscreen. Once a layer has presented a drawable, Core
// Animation can hold it from an implicit transaction on a dispatch worker
// thread until that thread exits, which no host code controls; an offscreen
// editor paints through the same host and the same teardown without one, so
// a layer alive after close there is ours.
// A layer that has presented drawables has one more way to outlive its
// editor: Metal touches the layer on a dispatch worker around each
// presentation, which opens a Core Animation transaction there that holds the
// layer until it is committed. The layer commits it from each drawable's
// presented handler. Metal can still touch the layer on that worker after the
// handler returns; the next handler that runs there commits that, so a closed
// layer can linger briefly but closed layers do not pile up. No window is
// ordered in.

// timing-stress-exempt: the clock only bounds waits for a release to land; no check depends on how long anything took.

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

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <pthread.h>
#include <string>
#include <thread>

namespace {

using namespace vellum::view;

class CountingRoot : public View {
  public:
    int paints = 0;
    void paint(vellum::canvas::Canvas&) override { ++paints; }
};

constexpr int kOpens = 3;

std::unique_ptr<PluginViewHost> make_host(View& root, bool offscreen) {
    PluginViewHost::Options options;
    options.size = {120, 80};
    options.use_gpu = true;
    options.offscreen = offscreen;
    options.background_rgb = 0x05070A;
    return PluginViewHost::create(root, options);
}

NSWindow* hidden_window() {
    // Never ordered in: nothing reaches the screen.
    NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 120, 80)
                                                   styleMask:NSWindowStyleMaskBorderless
                                                     backing:NSBackingStoreBuffered
                                                       defer:NO];
    window.releasedWhenClosed = NO;
    return window;
}

// Lets queued main-queue work and Core Animation commits run.
void drain_main_queue() {
    for (int i = 0; i < 5; ++i) {
        @autoreleasepool {
            [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                     beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
        }
    }
}

bool has_gpu(PluginViewHost* host) {
    CHECK(host != nullptr && host->gpu_surface() != nullptr);
    return host != nullptr && host->gpu_surface() != nullptr;
}

// Opens an editor, paints it in a hidden window, and closes it. Returns the
// view and its layer through weak references.
bool open_and_close(bool offscreen, bool detach_first, __weak NSView** view_out,
                    __weak CALayer** layer_out) {
    @autoreleasepool {
        CountingRoot root;
        auto host = make_host(root, offscreen);
        if (!has_gpu(host.get()))
            return false;
        NSWindow* window = hidden_window();
        NSView* view = (__bridge NSView*)host->native_handle();
        *view_out = view;
        *layer_out = view.layer;
        CHECK([view.layer isKindOfClass:[CAMetalLayer class]]);

        const auto frames = host->presented_frame_count();
        const int paints = root.paints;
        host->attach_to_parent((__bridge void*)window.contentView);
        CHECK(root.paints > paints);
        if (!offscreen)
            CHECK(host->presented_frame_count() > frames);

        if (detach_first)
            host->detach();
        host.reset();
        CHECK(window.contentView.subviews.count == 0);
        view = nil;
        [window close];
    }
    drain_main_queue();
    return true;
}

// Opens a presenting editor in a window that is never ordered in. It presents
// its open frame, a resize and a few ordinary repaints, then closes. (A parent
// view in no window presents nothing until it gets one.)
bool present_and_close(__weak NSView** view_out, __weak CALayer** layer_out) {
    @autoreleasepool {
        CountingRoot root;
        auto host = make_host(root, /*offscreen=*/false);
        if (!has_gpu(host.get()))
            return false;
        NSWindow* window = hidden_window();
        NSView* view = (__bridge NSView*)host->native_handle();
        *view_out = view;
        *layer_out = view.layer;
        const auto frames = host->presented_frame_count();
        host->attach_to_parent((__bridge void*)window.contentView);
        host->set_size(160, 100);
        for (int i = 0; i < 4; ++i) {
            host->repaint();
            [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                     beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
        }
        CHECK(host->presented_frame_count() > frames + 1);
        host->detach();
        host.reset();
        view = nil;
        [window close];
    }
    drain_main_queue();
    return true;
}

// Counts presented handlers registered on Metal drawables, by wrapping
// -[CAMetalDrawable addPresentedHandler:] for the whole test process.
std::atomic<int> g_presented_handlers{0};
std::atomic<int> g_handlers_run{0};
std::atomic<int> g_handlers_left_open{0};
IMP g_add_presented_handler = nullptr;
// The last handler registered, unwrapped.
void (^g_last_presented_handler)(id<MTLDrawable>) = nil;

// Changes a layer nobody else holds on the calling thread, which opens an
// implicit Core Animation transaction there that retains it, and returns a
// weak reference: it reads nil once that transaction is committed.
__weak CALayer* open_transaction_on_this_thread() {
    CALayer* sentinel = [CALayer new];
    __weak CALayer* weak = sentinel;
    sentinel.opacity = 0.5f;
    return weak;
}

// Each presented handler runs after a transaction has been opened on its
// worker, the way Metal's release of the drawable opens one, and is checked
// to have committed it by the time it returns.
void counting_add_presented_handler(id self, SEL cmd, id block) {
    g_presented_handlers.fetch_add(1);
    void (^handler)(id<MTLDrawable>) = block;
    g_last_presented_handler = [handler copy];
    id checked = ^(id<MTLDrawable> drawable) {
        __weak CALayer* open = open_transaction_on_this_thread();
        handler(drawable);
        g_handlers_run.fetch_add(1);
        // On the main thread the run loop commits, and the handler must not.
        if (open != nil && pthread_main_np() == 0)
            g_handlers_left_open.fetch_add(1);
    };
    reinterpret_cast<void (*)(id, SEL, id)>(g_add_presented_handler)(self, cmd, checked);
}

bool count_presented_handlers() {
    if (g_add_presented_handler)
        return true;
    CAMetalLayer* probe = [CAMetalLayer layer];
    probe.device = MTLCreateSystemDefaultDevice();
    probe.drawableSize = CGSizeMake(8, 8);
    id<CAMetalDrawable> drawable = [probe nextDrawable];
    if (!drawable)
        return false;
    Class cls = [(id)drawable class];
    SEL sel = @selector(addPresentedHandler:);
    Method m = class_getInstanceMethod(cls, sel);
    if (!m)
        return false;
    class_addMethod(cls, sel, method_getImplementation(m), method_getTypeEncoding(m));
    m = class_getInstanceMethod(cls, sel);
    g_add_presented_handler =
        method_setImplementation(m, reinterpret_cast<IMP>(counting_add_presented_handler));
    return true;
}

FRAMEWORK_TEST(every_presented_drawable_commits_its_core_animation_transaction) {
    // Every drawable the editor acquires gets a presented handler, and each
    // handler commits the transaction open on its worker when it runs. The
    // test opens one on the worker before the handler, so this holds without
    // depending on when Metal happens to touch the layer.
    CHECK(count_presented_handlers());
    const int before = g_presented_handlers.load();
    const int run_before = g_handlers_run.load();
    const int left_open_before = g_handlers_left_open.load();
    CountingRoot root;
    auto host = make_host(root, /*offscreen=*/false);
    if (!has_gpu(host.get()))
        return;
    // A view in no window queues its repaints until it gets one, so the
    // editor sits in a window that is never ordered in.
    NSWindow* window = hidden_window();
    const auto frames = host->presented_frame_count();
    host->attach_to_parent((__bridge void*)window.contentView);
    for (int i = 0; i < 4; ++i) {
        host->repaint();
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
    }
    const auto presented = host->presented_frame_count() - frames;
    CHECK(presented > 1);
    CHECK(static_cast<std::uint64_t>(g_presented_handlers.load() - before) >= presented);
    host->detach();
    [window close];
    // Presented handlers run on Metal's worker shortly after presentation.
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (g_handlers_run.load() - run_before < static_cast<int>(presented) &&
           std::chrono::steady_clock::now() < deadline)
        drain_main_queue();
    CHECK(g_handlers_run.load() - run_before >= static_cast<int>(presented));
    CHECK(g_handlers_left_open.load() == left_open_before);
}

std::atomic<int> g_flushes{0};
IMP g_flush = nullptr;

void counting_flush(id self, SEL cmd) {
    g_flushes.fetch_add(1);
    reinterpret_cast<void (*)(id, SEL)>(g_flush)(self, cmd);
}

// -[CAMetalLayer setDrawableSize:] can run a waiting drawable's presented
// handler on the main thread while it holds the layer's lock. A flush there
// commits, AppKit lays out, a host resizes the editor again and the layer
// takes its lock a second time, which aborts the process. Only a thread other
// than the main one, which has no run loop to commit for it, flushes.
FRAMEWORK_TEST(a_presented_handler_does_not_flush_core_animation_on_the_main_thread) {
    CHECK(count_presented_handlers());
    CountingRoot root;
    auto host = make_host(root, /*offscreen=*/false);
    if (!has_gpu(host.get()))
        return;
    NSView* view = (__bridge NSView*)host->native_handle();
    CAMetalLayer* layer = (CAMetalLayer*)view.layer;
    g_last_presented_handler = nil;
    @autoreleasepool {
        CHECK([layer nextDrawable] != nil);
    }
    void (^handler)(id<MTLDrawable>) = g_last_presented_handler;
    CHECK(handler != nil);
    if (handler == nil)
        return;
    Method flush = class_getClassMethod([CATransaction class], @selector(flush));
    g_flush = method_setImplementation(flush, reinterpret_cast<IMP>(counting_flush));
    const int before = g_flushes.load();
    handler(nil);
    const int on_main = g_flushes.load() - before;
    std::thread([handler] { handler(nil); }).join();
    const int on_worker = g_flushes.load() - before - on_main;
    method_setImplementation(flush, g_flush);
    CHECK(on_main == 0);
    CHECK(on_worker == 1);
    g_last_presented_handler = nil;
}

FRAMEWORK_TEST(closing_an_offscreen_editor_releases_its_view_and_layer_on_every_reopen) {
    for (int i = 0; i < kOpens; ++i) {
        __weak NSView* view = nil;
        __weak CALayer* layer = nil;
        if (!open_and_close(/*offscreen=*/true, /*detach_first=*/true, &view, &layer))
            return;
        // A view that skipped [super dealloc] reads nil here too, but it never
        // releases its layer: the layer is the proof the view was freed.
        CHECK(view == nil);
        CHECK(layer == nil);
    }
}

FRAMEWORK_TEST(destroying_an_attached_offscreen_editor_releases_its_layer) {
    // A host that destroys the editor without detaching it first.
    __weak NSView* view = nil;
    __weak CALayer* layer = nil;
    if (!open_and_close(/*offscreen=*/true, /*detach_first=*/false, &view, &layer))
        return;
    CHECK(view == nil);
    CHECK(layer == nil);
}

FRAMEWORK_TEST(presenting_editors_reopened_in_turn_do_not_accumulate_layers) {
    // Each reopen releases its view. A closed layer can stay held for a while
    // by a transaction Metal opens on its worker after the presented handler
    // has run, until the next handler there commits it, so a few may linger
    // but they do not pile up. That the handler commits is checked
    // deterministically above; this is the end-to-end bound.
    constexpr int kReopens = 6;
    constexpr int kMayLinger = 2;
    __weak CALayer* layers[kReopens] = {};
    for (int i = 0; i < kReopens; ++i) {
        __weak NSView* view = nil;
        // present_and_close checks that each reopen presents again.
        if (!present_and_close(&view, &layers[i]))
            return;
        CHECK(view == nil);
    }
    const auto still_held = [&] {
        int held = 0;
        for (auto& layer : layers)
            held += layer != nil;
        return held;
    };
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
    while (still_held() > 0 && std::chrono::steady_clock::now() < deadline)
        drain_main_queue();
    const int held = still_held();
    std::printf("presenting reopens: %d of %d layers still held after close\n", held, kReopens);
    CHECK(held <= kMayLinger);
}

FRAMEWORK_TEST(a_closed_editor_gives_up_its_layers_drawables) {
    // Whoever still holds the layer after close (Core Animation, or a host
    // that kept the view) holds an empty one-pixel layer, not the editor's
    // drawables.
    CAMetalLayer* held = nil;
    @autoreleasepool {
        CountingRoot root;
        auto host = make_host(root, /*offscreen=*/false);
        if (!has_gpu(host.get()))
            return;
        NSWindow* window = hidden_window();
        held = (CAMetalLayer*)((__bridge NSView*)host->native_handle()).layer;
        host->attach_to_parent((__bridge void*)window.contentView);
        CHECK(held.drawableSize.width > 1);
        host->detach();
        host.reset();
        [window close];
    }
    drain_main_queue();
    CHECK(held.contents == nil);
    CHECK(held.drawableSize.width == 1);
    CHECK(held.drawableSize.height == 1);
}

} // namespace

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
