// The GPU window host's frame settles hover under a pointer that did not move.
// It does so after the frame's layout and before its paint, so the frame that
// shows content moved under the pointer also shows it hovered. The hover pass
// runs widget callbacks inside the frame, and one may destroy the host itself;
// the frame must then stop touching it.
//
// Windows are created hidden and never ordered in. Their frames come from the
// hidden-window frame timer, which drives the same frame callback the display
// link does. The test runs with MallocScribble, so a use of the freed host
// faults instead of reading stale bytes that still look valid.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#import <AppKit/AppKit.h>

#include <memory>
#include <string>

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
    bool watching = false;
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
        scene.host.reset();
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
    CHECK(scene.b->is_hovered());
    CHECK(!scene.a->is_hovered());

    // Let any work the destroyed host queued drain; it must find the host gone.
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
