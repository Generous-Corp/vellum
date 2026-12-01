// The CPU window host settles hover against the layout a draw has just
// completed, before it paints, so the draw that shows content moved under a
// still pointer also shows that content hovered. The window is created hidden
// and never ordered in; the draw is requested into a bitmap.

#include "framework_test.hpp"

#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#import <AppKit/AppKit.h>

#include <memory>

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
    bool painted_at_left = false;
    bool hovered_when_painted = false;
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

} // namespace

int main() {
    @autoreleasepool {
        return framework_test::run_all();
    }
}
