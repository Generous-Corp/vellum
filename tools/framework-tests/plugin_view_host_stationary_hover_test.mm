// A plug-in editor settles hover under a pointer that did not move: content
// scrolled or reordered under it gets the hover a pointer movement would have
// produced. A repaint request queues the frame on the main run loop, and the
// frame queues the settle in turn rather than running hover callbacks inside
// whatever handler it ran from; the settle repaints when hover changed. A
// hover callback may destroy the host, and a queued settle must then do
// nothing. The window is never ordered in; frames are
// requested the way any repaint is, through the host view's -setNeedsDisplay:.
//
// A use of the destroyed host must fault rather than read stale bytes that
// still look valid. Under AddressSanitizer the sanitizer reports it. Otherwise
// this test replaces operator delete: while the hover callback destroys the
// host, every block freed is filled with 0x01 bytes and kept. In that pattern
// every pointer is unmapped and faults when followed, and every bool reads as
// true, so a flag check cannot quietly end a frame that is still using the
// freed host.

#include "frame_timing_environment.hpp"
#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/view/gesture.hpp>
#include <vellum/view/native_view_host.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <malloc/malloc.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <functional>
#include <new>
#include <stdexcept>
#include <vector>

#if defined(__has_feature)
#if __has_feature(address_sanitizer)
#define PLUGIN_HOVER_TEST_ASAN 1
#endif
#endif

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

#ifndef PLUGIN_HOVER_TEST_ASAN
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

class Cell : public View {
public:
    void on_mouse_enter() override { ++enters; }
    bool on_key_event(const KeyEvent&) override {
        if (on_key) on_key();
        return true;
    }
    void on_text_input(const TextInputEvent&) override {
        if (on_text) on_text();
    }
    // Runs inside layout, whenever a layout pass places this cell.
    void on_resized() override {
        if (on_resize) on_resize();
    }
    int enters = 0;
    std::function<void()> on_key;
    std::function<void()> on_text;
    std::function<void()> on_resize;
};

NSEvent* mouse_at(NSEventType type, NSView* view, CGFloat x, CGFloat y_from_top) {
    const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
    const NSPoint in_window = [view convertPoint:in_view toView:nil];
    const bool press = type == NSEventTypeLeftMouseDown || type == NSEventTypeLeftMouseUp;
    return [NSEvent mouseEventWithType:type
                              location:in_window
                         modifierFlags:0
                             timestamp:0
                          windowNumber:view.window.windowNumber
                               context:nil
                           eventNumber:0
                            clickCount:press ? 1 : 0
                              pressure:press ? 1.0f : 0.0f];
}

NSEvent* moved_at(NSView* view, CGFloat x, CGFloat y_from_top) {
    return mouse_at(NSEventTypeMouseMoved, view, x, y_from_top);
}

// Runs work the host queued on the main queue, such as a deferred click.
void drain_main_queue() {
    for (int i = 0; i < 5; ++i)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
}

// Runs the main run loop for `seconds`, however much work keeps arriving.
void run_main_loop_for(double seconds) {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while ([end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

// A plug-in host in a borderless window that is never ordered in.
struct Editor {
    std::unique_ptr<PluginViewHost> host;
    NSView* view = nil;
    NSWindow* window = nil;

    bool open(View& root) {
        [NSApplication sharedApplication];
        PluginViewHost::Options options;
        options.size = {200, 100};
        host = PluginViewHost::create(root, options);
        CHECK(host != nullptr);
        if (!host) return false;
        view = (__bridge NSView*)host->native_handle();
        window = [[NSWindow alloc] initWithContentRect:NSMakeRect(80, 80, 200, 100)
                                             styleMask:NSWindowStyleMaskBorderless
                                               backing:NSBackingStoreBuffered
                                                 defer:YES];
        window.releasedWhenClosed = NO;
        window.contentView = view;
        CHECK(!window.visible);
        return true;
    }

    // Ask for one frame through the host's own repaint path. The host queues
    // the frame on the main queue.
    void paint_only() { [view setNeedsDisplay:YES]; }

    // One frame, then `between`, then the settle the frame queued. The host
    // queues its work as main run-loop blocks, which run in order: the frame
    // is queued ahead of `between`, and the settle the frame queues lands
    // behind it.
    void frame_then(void (^between)(void)) {
        paint_only();
        CFRunLoopPerformBlock(CFRunLoopGetMain(), kCFRunLoopCommonModes, between);
        drain_main_queue();
    }

    // One frame and the settle it queued.
    void frame() {
        paint_only();
        drain_main_queue();
    }
};

FRAMEWORK_TEST(a_frame_moves_hover_to_the_row_scrolled_under_a_still_pointer) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    auto list = std::make_unique<ScrollView>();
    ScrollView* scroll = list.get();
    framework_test::place(*scroll, {0, 0, 200, 100});
    std::vector<Cell*> rows;
    for (int i = 0; i < 10; ++i) {
        auto row = std::make_unique<Cell>();
        framework_test::place(*row, {0, static_cast<float>(i * 20), 200, 20});
        rows.push_back(row.get());
        scroll->add_child(std::move(row));
    }
    scroll->set_content_size({200, 200});
    root.add_child(std::move(list));

    Editor editor;
    if (!editor.open(root)) return;
    [editor.view mouseMoved:moved_at(editor.view, 50, 30)];
    CHECK(rows[1]->is_hovered());

    scroll->set_scroll(0, 40);  // row 3 now sits under y = 30
    editor.frame();
    CHECK(rows[3]->is_hovered());
    CHECK(rows[3]->enters == 1);
    CHECK(!rows[1]->is_hovered());
}

// Two cells in a row under a design viewport, which makes the host own layout.
// Reordering them moves nothing until the frame's layout pass.
struct Row {
    View root;
    Cell* a = nullptr;
    Cell* b = nullptr;
    Editor editor;

    bool open() {
        root.flex().direction = FlexDirection::row;
        for (Cell** slot : {&a, &b}) {
            auto cell = std::make_unique<Cell>();
            cell->flex().preferred_width = 100;
            cell->flex().preferred_height = 100;
            *slot = cell.get();
            root.add_child(std::move(cell));
        }
        if (!editor.open(root)) return false;
        editor.host->set_design_viewport(200, 100);
        // Run the frames and settle that opening queued, so a test starts with
        // nothing waiting on the main queue.
        drain_main_queue();
        CHECK(a->bounds().x == 0.0f);
        CHECK(b->bounds().x == 100.0f);
        [editor.view mouseMoved:moved_at(editor.view, 50, 50)];
        CHECK(a->is_hovered());
        CHECK(root.move_child_to_index(b, 0));
        CHECK(b->bounds().x == 100.0f);
        return true;
    }
};

FRAMEWORK_TEST(a_frame_hovers_the_view_its_own_layout_moved_under_the_pointer) {
    Row row;
    if (!row.open()) return;
    row.editor.frame();
    CHECK(row.b->bounds().x == 0.0f);
    CHECK(row.b->is_hovered());
    CHECK(!row.a->is_hovered());
}

FRAMEWORK_TEST(a_hover_callback_that_destroys_the_host_ends_the_frame_safely) {
    Row row;
    if (!row.open()) return;
    bool destroyed = false;
    row.b->on_hover_enter = [&] {
        destroyed = true;
        g_watched_block = dynamic_cast<void*>(row.editor.host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        row.editor.host.reset();
        g_keep_freed_blocks = false;
    };
    row.editor.frame();
    CHECK(destroyed);
    CHECK(row.editor.host == nullptr);
    CHECK(row.b->is_hovered());
#ifndef PLUGIN_HOVER_TEST_ASAN
    // The host's own storage went through the replacement, so it is poisoned.
    CHECK(g_watched_block_kept);
#endif
}

// The exit callback of a pointer move hides the view the pointer left and
// repaints. The frame that request queues must not settle hover at the old
// position and leave what lay beneath it hovered.
FRAMEWORK_TEST(an_exit_callback_that_repaints_leaves_only_the_view_under_the_pointer_hovered) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* under = nullptr;
    Cell* over = nullptr;
    Cell* right = nullptr;
    for (Cell** slot : {&under, &over, &right}) {
        auto cell = std::make_unique<Cell>();
        *slot = cell.get();
        root.add_child(std::move(cell));
    }
    framework_test::place(*under, {0, 0, 100, 100});
    framework_test::place(*over, {0, 0, 100, 100});
    framework_test::place(*right, {100, 0, 100, 100});

    Editor editor;
    if (!editor.open(root)) return;
    [editor.view mouseMoved:moved_at(editor.view, 50, 50)];
    CHECK(over->is_hovered());

    over->on_hover_leave = [&] {
        over->set_visible(false);
        root.request_repaint();
    };
    [editor.view mouseMoved:moved_at(editor.view, 150, 50)];
    drain_main_queue();
    CHECK(right->is_hovered());
    CHECK(!under->is_hovered());
    CHECK(under->enters == 0);
    CHECK(!over->is_hovered());
}

// A click handler changes layout and repaints. Hover callbacks wait until the
// handler has returned.
FRAMEWORK_TEST(a_click_handler_that_repaints_gets_its_hover_callbacks_afterwards) {
    Row row;
    if (!row.open()) return;
    // Undo the reorder open() made, so the click starts from a settled tree.
    CHECK(row.root.move_child_to_index(row.a, 0));
    row.editor.frame();
    CHECK(row.a->is_hovered());

    int enters_inside = -1;
    bool clicked = false;
    row.a->on_click = [&] {
        clicked = true;
        row.root.move_child_to_index(row.b, 0);
        row.root.request_repaint();
        enters_inside = row.b->enters;
    };
    [row.editor.view mouseDown:mouse_at(NSEventTypeLeftMouseDown, row.editor.view, 50, 50)];
    [row.editor.view mouseUp:mouse_at(NSEventTypeLeftMouseUp, row.editor.view, 50, 50)];
    drain_main_queue();
    CHECK(clicked);
    CHECK(enters_inside == 0);
    CHECK(row.b->is_hovered());
    CHECK(row.b->enters == 1);
    CHECK(!row.a->is_hovered());
}

// A hover callback that throws must not stop later frames from settling.
FRAMEWORK_TEST(a_throwing_hover_callback_does_not_stop_later_settles) {
    Row row;
    if (!row.open()) return;
    bool threw = false;
    row.b->on_hover_enter = [&threw] {
        threw = true;
        throw std::runtime_error("hover callback failed");
    };
    // The settle runs from the main queue; its failure is logged there and
    // never reaches the code that asked for the frame.
    row.editor.frame();
    CHECK(threw);
    row.b->on_hover_enter = nullptr;

    CHECK(row.root.move_child_to_index(row.a, 0));
    row.editor.frame();
    CHECK(row.a->bounds().x == 0.0f);
    CHECK(row.a->is_hovered());
    CHECK(!row.b->is_hovered());
}

// A root whose own area is not a hit target, so a press there reaches nothing.
class OpenRoot : public View {
public:
    View* hit_test(vellum::view::Point p) override {
        View* hit = View::hit_test(p);
        return hit == this ? nullptr : hit;
    }
};

// A press that reaches no view still holds the button down: no stationary
// hover until the release.
FRAMEWORK_TEST(a_press_that_hits_nothing_holds_hover_until_release) {
    OpenRoot root;
    root.set_bounds({0, 0, 200, 100});
    auto owned = std::make_unique<Cell>();
    Cell* cell = owned.get();
    framework_test::place(*cell, {100, 0, 100, 100});
    root.add_child(std::move(owned));

    Editor editor;
    if (!editor.open(root)) return;
    [editor.view mouseMoved:moved_at(editor.view, 50, 50)];
    CHECK(!cell->is_hovered());

    [editor.view mouseDown:mouse_at(NSEventTypeLeftMouseDown, editor.view, 50, 50)];
    framework_test::place(*cell, {0, 0, 100, 100});
    editor.frame();
    CHECK(!cell->is_hovered());

    [editor.view mouseUp:mouse_at(NSEventTypeLeftMouseUp, editor.view, 50, 50)];
    drain_main_queue();
    CHECK(cell->is_hovered());
}

// Claims every press the moment it lands.
class ClaimOnPress : public GestureRecognizer {
protected:
    void on_pointer_event(const MouseEvent& event, const GestureContext&) override {
        if (event.phase == MousePhase::press)
            transition_to(GestureState::began);
        else if (event.phase == MousePhase::release)
            transition_to(GestureState::ended);
    }
};

// A press a recognizer claims reaches no view, but the button is still down.
FRAMEWORK_TEST(a_press_a_recognizer_claims_holds_hover_until_release) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    Cell* a = nullptr;
    Cell* b = nullptr;
    for (Cell** slot : {&a, &b}) {
        auto cell = std::make_unique<Cell>();
        *slot = cell.get();
        root.add_child(std::move(cell));
    }
    framework_test::place(*a, {0, 0, 100, 100});
    framework_test::place(*b, {100, 0, 100, 100});
    root.add_gesture_recognizer(std::make_unique<ClaimOnPress>());
    int presses = 0;
    a->on_pointer_event = [&](const MouseEvent& e) {
        if (e.phase == MousePhase::press) ++presses;
    };

    Editor editor;
    if (!editor.open(root)) return;
    [editor.view mouseMoved:moved_at(editor.view, 50, 50)];
    CHECK(a->is_hovered());

    [editor.view mouseDown:mouse_at(NSEventTypeLeftMouseDown, editor.view, 50, 50)];
    CHECK(presses == 0);  // the recognizer took the press
    framework_test::place(*a, {100, 0, 100, 100});
    framework_test::place(*b, {0, 0, 100, 100});
    editor.frame();
    CHECK(!b->is_hovered());

    [editor.view mouseUp:mouse_at(NSEventTypeLeftMouseUp, editor.view, 50, 50)];
    editor.frame();
    CHECK(b->is_hovered());
}

// A right-click (contextmenu) handler changes layout and repaints. Hover
// callbacks wait until the queue runs, after the handler has returned.
FRAMEWORK_TEST(a_context_menu_handler_that_repaints_gets_its_hover_callbacks_afterwards) {
    Row row;
    if (!row.open()) return;
    CHECK(row.root.move_child_to_index(row.a, 0));
    row.editor.frame();
    CHECK(row.a->is_hovered());

    int enters_inside = -1;
    bool opened = false;
    row.a->on_context_menu = [&](vellum::view::Point) {
        opened = true;
        row.root.move_child_to_index(row.b, 0);
        row.root.request_repaint();
        enters_inside = row.b->enters;
    };
    [row.editor.view rightMouseDown:mouse_at(NSEventTypeRightMouseDown, row.editor.view, 50, 50)];
    CHECK(opened);
    CHECK(enters_inside == 0);
    // The right button is still down: no stationary hover yet.
    drain_main_queue();
    CHECK(!row.b->is_hovered());
    [row.editor.view rightMouseUp:mouse_at(NSEventTypeRightMouseUp, row.editor.view, 50, 50)];
    drain_main_queue();
    CHECK(row.b->is_hovered());
    CHECK(row.b->enters == 1);
    CHECK(!row.a->is_hovered());
}

// A timer changes layout and repaints; the settle runs after the timer.
FRAMEWORK_TEST(a_timer_that_repaints_settles_after_it_returns) {
    Row row;
    if (!row.open()) return;
    CHECK(row.root.move_child_to_index(row.a, 0));
    row.editor.frame();
    CHECK(row.a->is_hovered());

    __block int enters_inside = -1;
    __block bool fired = false;
    View* root = &row.root;
    Cell* b = row.b;
    [NSTimer scheduledTimerWithTimeInterval:0.0
                                    repeats:NO
                                      block:^(NSTimer*) {
                                          fired = true;
                                          root->move_child_to_index(b, 0);
                                          root->request_repaint();
                                          enters_inside = b->enters;
                                      }];
    drain_main_queue();
    CHECK(fired);
    CHECK(enters_inside == 0);
    CHECK(row.b->is_hovered());
    CHECK(!row.a->is_hovered());
}

// Key and text handlers change the tree and repaint; each settle runs after
// its handler.
FRAMEWORK_TEST(key_and_text_handlers_that_repaint_get_hover_callbacks_afterwards) {
    Row row;
    if (!row.open()) return;
    CHECK(row.root.move_child_to_index(row.a, 0));
    row.editor.frame();
    CHECK(row.a->is_hovered());

    int b_enters_inside = -1;
    row.a->on_key = [&] {
        row.root.move_child_to_index(row.b, 0);
        row.root.request_repaint();
        b_enters_inside = row.b->enters;
    };
    KeyEvent key;
    key.key = KeyCode::escape;
    CHECK(deliver_key_event(*row.a, key));
    CHECK(b_enters_inside == 0);
    drain_main_queue();
    CHECK(row.b->is_hovered());

    const int a_enters = row.a->enters;
    int a_enters_inside = -1;
    row.b->on_text = [&] {
        row.root.move_child_to_index(row.a, 0);
        row.root.request_repaint();
        a_enters_inside = row.a->enters;
    };
    TextInputEvent text;
    text.text = "x";
    CHECK(deliver_text_input(*row.b, text));
    CHECK(a_enters_inside == a_enters);
    drain_main_queue();
    CHECK(row.a->is_hovered());
    CHECK(row.a->enters == a_enters + 1);
}

// The host is destroyed while a settle it queued is still waiting; the queued
// settle must do nothing.
FRAMEWORK_TEST(a_settle_queued_by_a_destroyed_host_does_nothing) {
    Row row;
    if (!row.open()) return;
    Row* r = &row;
    // The frame lays b out under the pointer and queues the settle; the host
    // is destroyed before the settle runs.
    row.editor.frame_then(^{
        CHECK(r->b->bounds().x == 0.0f);
        g_watched_block = dynamic_cast<void*>(r->editor.host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        r->editor.host.reset();
        g_keep_freed_blocks = false;
    });
    CHECK(row.editor.host == nullptr);
    CHECK(!row.b->is_hovered());
    CHECK(row.a->is_hovered());
#ifndef PLUGIN_HOVER_TEST_ASAN
    CHECK(g_watched_block_kept);
#endif
}

// A layout callback throws inside the queued settle. The failure is logged
// inside the block, and a later frame still lays out and settles.
FRAMEWORK_TEST(a_layout_callback_that_throws_in_a_queued_settle_is_contained) {
    Row row;
    if (!row.open()) return;
    row.editor.frame();
    CHECK(row.b->is_hovered());

    bool armed = false;
    bool threw = false;
    row.a->on_resize = [&] {
        if (!armed) return;
        armed = false;
        threw = true;
        throw std::runtime_error("layout callback failed");
    };
    Row* r = &row;
    bool* arm = &armed;
    // The frame queues a settle with layout current; layout is then made
    // pending, and the settle's layout throws.
    row.editor.frame_then(^{
        CHECK(r->root.move_child_to_index(r->a, 0));
        *arm = true;
    });
    CHECK(threw);

    row.editor.frame();
    CHECK(row.a->bounds().x == 0.0f);
    CHECK(row.a->is_hovered());
    CHECK(!row.b->is_hovered());
}

// A layout callback destroys the host inside the queued settle; the settle
// must stop there.
FRAMEWORK_TEST(a_layout_callback_that_destroys_the_host_ends_the_queued_settle) {
    Row row;
    if (!row.open()) return;
    row.editor.frame();
    CHECK(row.b->is_hovered());

    bool armed = false;
    bool destroyed = false;
    row.a->on_resize = [&] {
        if (!armed) return;
        armed = false;
        destroyed = true;
        g_watched_block = dynamic_cast<void*>(row.editor.host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        row.editor.host.reset();
        g_keep_freed_blocks = false;
    };
    Row* r = &row;
    bool* arm = &armed;
    row.editor.frame_then(^{
        CHECK(r->root.move_child_to_index(r->a, 0));
        *arm = true;
    });
    CHECK(destroyed);
    CHECK(row.editor.host == nullptr);
    CHECK(row.b->is_hovered());  // the settle stopped before re-evaluating
#ifndef PLUGIN_HOVER_TEST_ASAN
    CHECK(g_watched_block_kept);
#endif
}

// Layout that depends on hover: the first cell narrows while hovered, which
// puts the pointer on its neighbour, which un-hovers it, which widens it
// again. Settles must stop after a bounded chain instead of repainting on
// every pass of the run loop, and real pointer input settles again.
// A root that counts how often the pointer is hit-tested against it. One
// frame and its hover settle do it a few times (3 on macOS 27).
class CountingRoot : public View {
public:
    View* hit_test(vellum::view::Point local_point) override {
        ++hit_tests;
        return View::hit_test(local_point);
    }
    int hit_tests = 0;
};

// A host without a GPU device never gets a drawable, so a frame it could not
// paint is not run again: one request hit-tests a few times, however long the
// run loop then runs. A host that ran it again each refresh, backing off,
// hit-tests 3 more times per retry.
FRAMEWORK_TEST(a_host_without_a_device_does_not_run_a_frame_again) {
    CountingRoot root;
    root.set_bounds({0, 0, 200, 100});
    Editor editor;
    if (!editor.open(root)) return;
    CHECK(!editor.host->is_gpu_backed());  // control: no device in this test
    [editor.view mouseMoved:moved_at(editor.view, 50, 50)];
    run_main_loop_for(0.1);
    const int before = root.hit_tests;
    editor.paint_only();
    run_main_loop_for(1.0);
    const int settles = root.hit_tests - before;
    std::printf("no device: one frame hit-tested the pointer %d time(s) in 1 s\n", settles);
    CHECK(settles >= 1);  // control: the frame's settle ran
    CHECK(settles <= 5);
}

FRAMEWORK_TEST(hover_dependent_layout_settles_a_bounded_number_of_times) {
    View root;
    root.flex().direction = FlexDirection::row;
    Cell* a = nullptr;
    Cell* b = nullptr;
    for (Cell** slot : {&a, &b}) {
        auto cell = std::make_unique<Cell>();
        cell->flex().preferred_width = 100;
        cell->flex().preferred_height = 100;
        *slot = cell.get();
        root.add_child(std::move(cell));
    }
    a->on_hover_enter = [&] {
        a->flex().preferred_width = 80;
        a->invalidate_layout();
        root.request_repaint();
    };
    a->on_hover_leave = [&] {
        a->flex().preferred_width = 100;
        a->invalidate_layout();
        root.request_repaint();
    };

    Editor editor;
    if (!editor.open(root)) return;
    editor.host->set_design_viewport(200, 100);
    const auto transitions = [&] { return a->enters + b->enters; };

    // Each wait gives the chain until the deadline to start, then time to
    // run on past its bound if it does not stop.
    [editor.view mouseMoved:moved_at(editor.view, 90, 50)];
    framework_test::run_main_loop_until([&] { return transitions() >= 2; });
    run_main_loop_for(0.2);
    const int settled = transitions();
    CHECK(settled >= 2);  // it did oscillate
    CHECK(settled <= 4);  // and stopped

    [editor.view mouseMoved:moved_at(editor.view, 90, 50)];
    const int after_move = transitions();
    framework_test::run_main_loop_until([&] { return transitions() > after_move; });
    run_main_loop_for(0.2);
    CHECK(transitions() > after_move);       // input settles again
    CHECK(transitions() <= after_move + 3);  // and stops again
}

// A layout callback in the frame's own layout pass destroys the host. The
// frame must stop there: no settle queued, no GPU frame.
FRAMEWORK_TEST(a_layout_callback_that_destroys_the_host_ends_the_frame) {
    Row row;
    if (!row.open()) return;
    row.editor.frame();
    CHECK(row.b->is_hovered());

    bool armed = false;
    bool destroyed = false;
    row.a->on_resize = [&] {
        if (!armed) return;
        armed = false;
        destroyed = true;
        g_watched_block = dynamic_cast<void*>(row.editor.host.get());
        g_watched_block_kept = false;
        g_keep_freed_blocks = true;
        row.editor.host.reset();
        g_keep_freed_blocks = false;
    };
    CHECK(row.root.move_child_to_index(row.a, 0));  // layout pending
    armed = true;
    row.editor.frame();  // the frame's layout destroys the host
    CHECK(destroyed);
    CHECK(row.editor.host == nullptr);
    CHECK(row.b->is_hovered());  // nothing settled after the host was gone
#ifndef PLUGIN_HOVER_TEST_ASAN
    CHECK(g_watched_block_kept);
#endif
}

// The settle publishes the cursor of the content now under the still pointer;
// AppKit would not ask again until the pointer moved.
FRAMEWORK_TEST(a_settle_publishes_the_cursor_of_the_view_now_under_the_pointer) {
    Row row;
    if (!row.open()) return;
    row.b->set_cursor(View::CursorStyle::pointer);
    [[NSCursor IBeamCursor] set];
    row.editor.frame();  // b slides under the pointer
    CHECK(row.b->is_hovered());
    CHECK(NSCursor.currentCursor == NSCursor.pointingHandCursor);
}

// Cells beside a native child pane. The pointer stays at x = 50.
struct NativeScene {
    View root;
    Cell* a = nullptr;
    Cell* b = nullptr;
    NativeViewHost* pane = nullptr;
    NSView* child = nil;
    Editor editor;

    bool open(vellum::view::Rect pane_bounds) {
        root.set_bounds({0, 0, 300, 100});
        a = nullptr;
        for (Cell** slot : {&a, &b}) {
            auto cell = std::make_unique<Cell>();
            *slot = cell.get();
            root.add_child(std::move(cell));
        }
        framework_test::place(*a, {0, 0, 100, 100});
        framework_test::place(*b, {100, 0, 100, 100});
        child = [[NSView alloc] initWithFrame:NSZeroRect];
        auto owned = std::make_unique<NativeViewHost>();
        pane = owned.get();
        pane->set_native_child((__bridge void*)child);
        root.add_child(std::move(owned));
        if (!editor.open(root)) return false;
        root.set_bounds({0, 0, 300, 100});
        move_pane(pane_bounds);
        return pane->is_native_attached();
    }

    void move_pane(vellum::view::Rect bounds) {
        framework_test::place(*pane, bounds);
        pane->update_native_layout();
    }

    ~NativeScene() { root.set_plugin_view_host(nullptr); }
};

// A native child slides onto the still pointer: the pointer is over the
// child now, so no Vellum hover is settled beneath it.
FRAMEWORK_TEST(a_native_child_that_moves_onto_a_still_pointer_stops_the_settle) {
    NativeScene scene;
    CHECK(scene.open({200, 0, 100, 100}));
    [scene.editor.view mouseMoved:moved_at(scene.editor.view, 50, 50)];
    CHECK(scene.a->is_hovered());

    framework_test::place(*scene.a, {100, 0, 100, 100});
    framework_test::place(*scene.b, {0, 0, 100, 100});
    scene.move_pane({0, 0, 100, 100});
    const int pane_was = scene.pane->is_hovered() ? 1 : 0;
    scene.editor.frame();
    // No settle ran: hover stays as the last pointer event left it, and
    // neither the pane on top nor the cell beneath it is entered.
    CHECK(pane_was == 0);
    CHECK(!scene.pane->is_hovered());
    CHECK(!scene.b->is_hovered());
    CHECK(scene.a->is_hovered());
}

// A native child slides off the still pointer: Vellum content is under it
// again, so the settle hovers it.
FRAMEWORK_TEST(a_native_child_that_moves_off_a_still_pointer_lets_the_settle_run) {
    NativeScene scene;
    CHECK(scene.open({0, 0, 100, 100}));
    [scene.editor.view mouseMoved:moved_at(scene.editor.view, 50, 50)];

    scene.move_pane({200, 0, 100, 100});
    framework_test::place(*scene.b, {0, 0, 100, 100});
    scene.editor.frame();
    CHECK(scene.b->is_hovered());
}

} // namespace

int main() {
    @autoreleasepool {
        return framework_test::run_all();
    }
}
