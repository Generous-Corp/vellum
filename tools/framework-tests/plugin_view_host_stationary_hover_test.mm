// A plug-in editor's frame settles hover under a pointer that did not move:
// content scrolled or reordered under it gets the hover a pointer movement
// would have produced. The frame lays out first, so a design-viewport layout
// change is hovered on the frame that paints it. A hover callback in that
// frame may destroy the host, and the frame must then stop touching it. The
// window is never ordered in; frames are requested the way any repaint is,
// through the host view's -setNeedsDisplay:.
//
// A use of the destroyed host must fault rather than read stale bytes that
// still look valid. Under AddressSanitizer the sanitizer reports it. Otherwise
// this test replaces operator delete: while the hover callback destroys the
// host, every block freed is filled with 0x01 bytes and kept. In that pattern
// every pointer is unmapped and faults when followed, and every bool reads as
// true, so a flag check cannot quietly end a frame that is still using the
// freed host.

#include "framework_test.hpp"

#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <malloc/malloc.h>

#include <cstdlib>
#include <cstring>
#include <memory>
#include <new>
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
    int enters = 0;
};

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

    // One frame through the host's own repaint path.
    void frame() { [view setNeedsDisplay:YES]; }
};

FRAMEWORK_TEST(a_frame_moves_hover_to_the_row_scrolled_under_a_still_pointer) {
    View root;
    root.set_bounds({0, 0, 200, 100});
    auto list = std::make_unique<ScrollView>();
    ScrollView* scroll = list.get();
    scroll->set_bounds({0, 0, 200, 100});
    std::vector<Cell*> rows;
    for (int i = 0; i < 10; ++i) {
        auto row = std::make_unique<Cell>();
        row->set_bounds({0, static_cast<float>(i * 20), 200, 20});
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

} // namespace

int main() {
    @autoreleasepool {
        return framework_test::run_all();
    }
}
