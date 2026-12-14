// The GPU window host's frame settles hover under a pointer that did not move.
// It does so after the frame's layout and before its paint, so the frame that
// shows content moved under the pointer also shows it hovered. The hover pass
// runs widget callbacks inside the frame, and one may destroy the host itself;
// the frame must then stop touching it.
//
// Windows are created hidden and never ordered in. Their frames come from the
// hidden-window frame timer, which drives the same frame callback the display
// link does.
//
// A use of the destroyed host must fault rather than read stale bytes that
// still look valid. Under AddressSanitizer the sanitizer reports it. Otherwise
// this test replaces operator delete: while the hover callback destroys the
// host, every block freed is filled with a poison pattern and kept, so a later
// read of a host member yields a poisoned pointer and faults at once, and no
// new allocation can take the host's place.
//
// timing-stress-exempt: the clock only bounds how long each run-loop pass
// waits; every check is about which frame showed hover, not when.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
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
#include <string>

#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define GPU_HOVER_TEST_ASAN 1
#endif
#endif

namespace {

bool g_keep_freed_blocks = false;
const void* g_watched_block = nullptr;
bool g_watched_block_kept = false;

void release_block(void* block) noexcept {
    if (!block) return;
    if (g_keep_freed_blocks) {
        std::memset(block, 0xA5, malloc_size(block));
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

#ifndef GPU_HOVER_TEST_ASAN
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

void stop_application() {
    [NSApp stop:nil];
    // -stop: takes effect after the next event, so post one.
    [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                        location:NSZeroPoint
                                   modifierFlags:0
                                       timestamp:0
                                    windowNumber:0
                                         context:nil
                                         subtype:0
                                           data1:0
                                           data2:0]
             atStart:NO];
}

// Records how it looked the first time it painted at the left edge, and ends
// the run there.
class PaintProbe : public View {
public:
    void paint(vellum::canvas::Canvas&) override {
        if (bounds().x != 0.0f || !watching || painted_at_left) return;
        painted_at_left = true;
        hovered_when_painted = is_hovered();
        stop_application();
    }
    // Runs inside layout, whenever a layout pass places this view.
    void on_resized() override {
        if (on_resize) on_resize();
    }
    bool watching = false;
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

std::unique_ptr<WindowHost> make_hidden_host(View& root) {
    WindowOptions options;
    options.title = "stationary hover";
    options.width = 200;
    options.height = 100;
    options.use_gpu = true;
    options.initially_hidden = true;
    return WindowHost::create(root, options);
}

// Bound a run: if no frame ever reaches the hover pass, stop anyway and report
// it rather than hanging.
NSTimer* arm_deadline(bool* timed_out) {
    return [NSTimer scheduledTimerWithTimeInterval:10.0
                                           repeats:NO
                                             block:^(NSTimer*) {
                                                 *timed_out = true;
                                                 stop_application();
                                             }];
}

// Two cells in a row, the pointer resting over the first. Reordering them is a
// layout-only change: nothing moves until the next layout pass.
struct Scene {
    View root;
    PaintProbe* a = nullptr;
    PaintProbe* b = nullptr;
    std::unique_ptr<WindowHost> host;
    NSView* content = nil;

    bool open() {
        root.flex().direction = FlexDirection::row;
        a = add_cell(root);
        b = add_cell(root);
        host = make_hidden_host(root);
        CHECK(host != nullptr);
        if (!host) return false;
        CHECK(host->is_gpu_backed());
        content = (__bridge NSView*)host->native_content_view_handle();
        CHECK(content != nil);
        if (!content) return false;
        CHECK(!content.window.visible);
        root.set_bounds({0, 0, 200, 100});
        root.layout_children_if_needed();
        CHECK(a->bounds().x == 0.0f);
        CHECK(b->bounds().x == 100.0f);
        [content mouseMoved:moved_at(content, 50, 50)];
        CHECK(a->is_hovered());
        return true;
    }

    void slide_b_under_the_pointer() {
        CHECK(root.move_child_to_index(b, 0));
        CHECK(b->bounds().x == 100.0f);
        host->repaint();
    }
};

FRAMEWORK_TEST(a_frame_paints_hover_settled_against_its_own_layout) {
    [NSApplication sharedApplication];
    Scene scene;
    if (!scene.open()) return;

    scene.b->watching = true;
    scene.slide_b_under_the_pointer();
    bool timed_out = false;
    NSTimer* deadline = arm_deadline(&timed_out);
    scene.host->run_event_loop_until([] { return true; });
    [deadline invalidate];

    CHECK(!timed_out);
    CHECK(scene.b->painted_at_left);
    CHECK(scene.b->hovered_when_painted);
    CHECK(scene.b->is_hovered());
    CHECK(!scene.a->is_hovered());
}

FRAMEWORK_TEST(a_hover_callback_that_destroys_the_host_ends_the_frame_safely) {
    [NSApplication sharedApplication];
    Scene scene;
    if (!scene.open()) return;

    bool destroyed = false;
    scene.b->on_hover_enter = [&] {
        destroyed = true;
        g_watched_block = dynamic_cast<void*>(scene.host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        scene.host.reset();
        g_keep_freed_blocks = false;
        stop_application();
    };
    scene.slide_b_under_the_pointer();
    bool timed_out = false;
    NSTimer* deadline = arm_deadline(&timed_out);
    // The loop belongs to the host the callback destroys. Nothing after the
    // application run returns reads the host, so the call may outlive it.
    WindowHost* running = scene.host.get();
    running->run_event_loop_until([] { return true; });
    [deadline invalidate];

    CHECK(!timed_out);
    CHECK(destroyed);
    CHECK(scene.host == nullptr);
#ifndef GPU_HOVER_TEST_ASAN
    // The host's own storage went through the replacement, so it is poisoned.
    CHECK(g_watched_block_kept);
#endif
    CHECK(scene.b->is_hovered());
    CHECK(!scene.a->is_hovered());

    // Let any work the destroyed host queued drain; it must find the host gone.
    for (int i = 0; i < 10; ++i)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
}

// A layout callback in the frame's own layout pass destroys the host; the
// frame must stop before it touches the host again.
FRAMEWORK_TEST(a_layout_callback_that_destroys_the_host_ends_the_frame_safely) {
    [NSApplication sharedApplication];
    Scene scene;
    if (!scene.open()) return;

    bool destroyed = false;
    scene.a->on_resize = [&] {
        if (destroyed) return;
        destroyed = true;
        g_watched_block = dynamic_cast<void*>(scene.host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        scene.host.reset();
        g_keep_freed_blocks = false;
        stop_application();
    };
    scene.slide_b_under_the_pointer();
    bool timed_out = false;
    NSTimer* deadline = arm_deadline(&timed_out);
    WindowHost* running = scene.host.get();
    running->run_event_loop_until([] { return true; });
    [deadline invalidate];

    CHECK(!timed_out);
    CHECK(destroyed);
    CHECK(scene.host == nullptr);
#ifndef GPU_HOVER_TEST_ASAN
    CHECK(g_watched_block_kept);
#endif
    for (int i = 0; i < 10; ++i)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
}

// A frame-clock subscriber destroys the host while the frame ticks the
// clock. The clock must survive its own tick, and the frame must stop before
// it touches the host again.
FRAMEWORK_TEST(a_frame_clock_subscriber_that_destroys_the_host_ends_the_frame_safely) {
    [NSApplication sharedApplication];
    Scene scene;
    if (!scene.open()) return;
    FrameClock* clock = scene.root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) return;

    bool destroyed = false;
    clock->subscribe([&](float) {
        if (destroyed) return false;
        destroyed = true;
        g_watched_block = dynamic_cast<void*>(scene.host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        scene.host.reset();
        g_keep_freed_blocks = false;
        stop_application();
        return false;
    });
    scene.host->repaint();
    bool timed_out = false;
    NSTimer* deadline = arm_deadline(&timed_out);
    WindowHost* running = scene.host.get();
    running->run_event_loop_until([] { return true; });
    [deadline invalidate];

    CHECK(!timed_out);
    CHECK(destroyed);
    CHECK(scene.host == nullptr);
#ifndef GPU_HOVER_TEST_ASAN
    CHECK(g_watched_block_kept);
#endif
    for (int i = 0; i < 10; ++i)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    @autoreleasepool {
        return framework_test::run_all();
    }
}
