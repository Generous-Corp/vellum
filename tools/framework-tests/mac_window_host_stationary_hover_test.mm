// The CPU window host settles hover against the layout a draw has just
// completed, before it paints, so the draw that shows content moved under a
// still pointer also shows that content hovered. The window is created hidden
// and never ordered in; the draw is requested into a bitmap.

#include "framework_test.hpp"

#include <vellum/view/frame_clock.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#import <AppKit/AppKit.h>

#include <malloc/malloc.h>

#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <new>

#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define CPU_HOVER_TEST_ASAN 1
#endif
#endif

// A use of a destroyed host must fault rather than read stale bytes that
// still look valid. Under AddressSanitizer the sanitizer reports it.
// Otherwise this test replaces operator delete: while a callback destroys the
// host, every block freed is filled with 0x01 bytes and kept, so pointers in
// it fault when followed and bools read as true.
namespace {

bool g_keep_freed_blocks = false;
const void* g_watched_block = nullptr;
bool g_watched_block_kept = false;

void release_block(void* block) noexcept {
    if (!block) return;
    if (g_keep_freed_blocks) {
        std::memset(block, 0x01, malloc_size(block));
        // Keep the optimizer from dropping the fill as a store to dead storage.
        asm volatile("" : : "r"(block) : "memory");
        if (block == g_watched_block) g_watched_block_kept = true;
        return;
    }
    std::free(block);
}

void* acquire_block(std::size_t size) {
    if (void* block = std::malloc(size ? size : 1)) return block;
    throw std::bad_alloc();
}

} // namespace

#ifndef CPU_HOVER_TEST_ASAN
void* operator new(std::size_t size) { return acquire_block(size); }
void* operator new[](std::size_t size) { return acquire_block(size); }
void* operator new(std::size_t size, const std::nothrow_t&) noexcept {
    return std::malloc(size ? size : 1);
}
void* operator new[](std::size_t size, const std::nothrow_t&) noexcept {
    return std::malloc(size ? size : 1);
}
void operator delete(void* block) noexcept { release_block(block); }
void operator delete[](void* block) noexcept { release_block(block); }
void operator delete(void* block, std::size_t) noexcept { release_block(block); }
void operator delete[](void* block, std::size_t) noexcept { release_block(block); }
void operator delete(void* block, const std::nothrow_t&) noexcept { release_block(block); }
void operator delete[](void* block, const std::nothrow_t&) noexcept { release_block(block); }
#endif

namespace {

using namespace vellum::view;

// Records how it looked the last time it painted at the left edge.
class PaintProbe : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        if (bounds().x != 0.0f) return;
        painted_at_left = true;
        hovered_when_painted = is_hovered();
    }
    // Runs inside layout, whenever a layout pass places this view.
    void on_resized() override {
        if (on_resize) on_resize();
    }
    bool painted_at_left = false;
    bool hovered_when_painted = false;
    std::function<void()> on_resize;
};

PaintProbe* add_cell(View& root) {
    auto owned = std::make_unique<PaintProbe>();
    PaintProbe* raw = owned.get();
    raw->flex().preferred_width = 100;
    raw->flex().preferred_height = 100;
    root.add_child(std::move(owned));
    return raw;
}

NSEvent* moved_at(NSView* view, CGFloat x, CGFloat y_from_top) {
    const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
    const NSPoint in_window = [view convertPoint:in_view toView:nil];
    return [NSEvent mouseEventWithType:NSEventTypeMouseMoved
                              location:in_window
                         modifierFlags:0
                             timestamp:0
                          windowNumber:view.window.windowNumber
                               context:nil
                           eventNumber:0
                            clickCount:0
                              pressure:0];
}

FRAMEWORK_TEST(a_draw_paints_hover_settled_against_its_own_layout) {
    [NSApplication sharedApplication];
    View root;
    root.flex().direction = FlexDirection::row;
    PaintProbe* a = add_cell(root);
    PaintProbe* b = add_cell(root);

    WindowOptions options;
    options.title = "stationary hover";
    options.width = 200;
    options.height = 100;
    options.use_gpu = false;
    options.initially_hidden = true;
    std::unique_ptr<WindowHost> host = WindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    NSView* content = (__bridge NSView*)host->native_content_view_handle();
    CHECK(content != nil);
    if (!content) return;
    CHECK(!content.window.visible);
    CHECK(content.window.acceptsMouseMovedEvents);

    root.set_bounds({0, 0, 200, 100});
    root.layout_children();
    CHECK(a->bounds().x == 0.0f);
    CHECK(b->bounds().x == 100.0f);
    [content mouseMoved:moved_at(content, 50, 50)];
    CHECK(a->is_hovered());

    // Reorder: only layout moves b under the still pointer, and it has not
    // run yet.
    CHECK(root.move_child_to_index(b, 0));
    CHECK(b->bounds().x == 100.0f);
    b->painted_at_left = false;

    NSBitmapImageRep* rep = [content bitmapImageRepForCachingDisplayInRect:content.bounds];
    [content cacheDisplayInRect:content.bounds toBitmapImageRep:rep];

    CHECK(b->painted_at_left);
    CHECK(b->hovered_when_painted);
    CHECK(b->is_hovered());
    CHECK(!a->is_hovered());
}

// A layout callback in the draw's own layout pass destroys the host. The
// draw must stop before it touches the host or the detached root again.
FRAMEWORK_TEST(a_layout_callback_that_destroys_the_host_ends_the_draw) {
    [NSApplication sharedApplication];
    View root;
    root.flex().direction = FlexDirection::row;
    PaintProbe* a = add_cell(root);
    PaintProbe* b = add_cell(root);

    WindowOptions options;
    options.title = "stationary hover";
    options.width = 200;
    options.height = 100;
    options.use_gpu = false;
    options.initially_hidden = true;
    std::unique_ptr<WindowHost> host = WindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    NSView* content = (__bridge NSView*)host->native_content_view_handle();
    CHECK(content != nil);
    if (!content) return;
    root.set_bounds({0, 0, 200, 100});
    root.layout_children();
    [content mouseMoved:moved_at(content, 50, 50)];
    CHECK(a->is_hovered());

    bool destroyed = false;
    a->on_resize = [&] {
        if (destroyed) return;
        destroyed = true;
        g_watched_block = dynamic_cast<void*>(host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        host.reset();
        g_keep_freed_blocks = false;
    };
    CHECK(root.move_child_to_index(b, 0));
    b->painted_at_left = false;
    NSBitmapImageRep* rep = [content bitmapImageRepForCachingDisplayInRect:content.bounds];
    [content cacheDisplayInRect:content.bounds toBitmapImageRep:rep];

    CHECK(destroyed);
    CHECK(host == nullptr);
    CHECK(!b->painted_at_left);  // the draw stopped before painting
#ifndef CPU_HOVER_TEST_ASAN
    CHECK(g_watched_block_kept);
#endif
}

// The window's timers run its frame callbacks and its idle callback. Either
// may close the window, and the timer then touches nothing of it.
void close_window_from_timer(bool idle) {
    [NSApplication sharedApplication];
    View root;
    WindowOptions options;
    options.title = "closed by a callback";
    options.width = 200;
    options.height = 100;
    options.use_gpu = false;
    options.initially_hidden = true;
    std::unique_ptr<WindowHost> host = WindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    bool closed = false;
    int later = 0;
    const auto close = [&] {
        g_watched_block = dynamic_cast<void*>(host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        host.reset();
        closed = true;
    };
    @autoreleasepool {
        if (idle) {
            host->set_idle_callback(close);
        } else {
            FrameClock* clock = root.frame_clock();
            CHECK(clock != nullptr);
            if (!clock) return;
            clock->subscribe([&](float) { close(); return true; });
            clock->subscribe([&](float) { ++later; return true; });
            // The timer starts with the next event the view takes.
            NSView* content = (__bridge NSView*)host->native_content_view_handle();
            [content mouseExited:moved_at(content, 50, 50)];
        }
    }
    NSDate* give_up = [NSDate dateWithTimeIntervalSinceNow:10];
    while (!closed && give_up.timeIntervalSinceNow > 0)
        [NSRunLoop.currentRunLoop runMode:NSDefaultRunLoopMode beforeDate:give_up];
    g_keep_freed_blocks = false;
    CHECK(closed);
    CHECK(later == 0);
#ifndef CPU_HOVER_TEST_ASAN
    CHECK(g_watched_block_kept);
#endif
}

FRAMEWORK_TEST(a_frame_callback_may_close_the_window) {
    close_window_from_timer(/*idle=*/false);
}

FRAMEWORK_TEST(an_idle_callback_may_close_the_window) {
    close_window_from_timer(/*idle=*/true);
}

FRAMEWORK_TEST(window_close_defers_destruction_until_the_idle_callback_returns) {
    [NSApplication sharedApplication];
    View root;
    WindowOptions options;
    options.initially_hidden = true;
    options.use_gpu = false;
    auto host = WindowHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) return;
    bool inside = false;
    host->set_idle_callback([&] {
        WindowHost::close(std::move(host));
        inside = root.frame_clock() != nullptr;
    });
    NSDate* deadline = [NSDate dateWithTimeIntervalSinceNow:2];
    while (host && deadline.timeIntervalSinceNow > 0)
        [NSRunLoop.currentRunLoop runMode:NSDefaultRunLoopMode beforeDate:deadline];
    CHECK(!host);
    CHECK(inside);
    CHECK(root.frame_clock() == nullptr);
}

FRAMEWORK_TEST(closing_the_primary_window_ends_its_application_loop) {
    [NSApplication sharedApplication];
    View root, child;
    WindowOptions options;
    options.use_gpu = false;
    options.initially_hidden = true;
    auto primary = WindowHost::create(root, options);
    options.secondary_window = true;
    auto secondary = WindowHost::create(child, options);
    CHECK(primary && secondary);
    if (!primary || !secondary) return;
    int calls = 0;
    primary->set_idle_callback([&] {
        if (++calls == 1) {
            WindowHost::close(std::move(secondary));
            return;
        }
        WindowHost::close(std::move(primary));
    });
    __block bool expired = false;
    NSTimer* deadline = [NSTimer scheduledTimerWithTimeInterval:3 repeats:NO block:^(NSTimer*) {
        expired = true;
        [NSApp stop:nil];
        [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                            location:NSZeroPoint modifierFlags:0 timestamp:0
                                        windowNumber:0 context:nil subtype:0 data1:0 data2:0]
                 atStart:NO];
    }];
    primary->run_event_loop();
    [deadline invalidate];
    CHECK(!expired);
    CHECK(calls == 2);
    CHECK(!primary && !secondary);
    CHECK(root.frame_clock() == nullptr);
}

} // namespace

int main() {
    @autoreleasepool {
        return framework_test::run_all();
    }
}
