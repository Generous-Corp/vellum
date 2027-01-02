// Deferred overlays (an open dropdown's menu) in the macOS plug-in view host's
// frames: drawn, gone after closing, drawn only in the editor that owns them,
// and drained with every frame. Frames are read back through
// capture_back_buffer_png(); presses and moves go straight to the editor's own
// view. No window is ever ordered in.

// timing-stress-exempt: the run loop spin only lets queued events drain for a bounded span; no check depends on how long anything took.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#import <AppKit/AppKit.h>

#include <cmath>
#include <cstdio>
#include <memory>
#include <string>

namespace {

using namespace vellum::view;

constexpr int kWidth = 400, kHeight = 300;

class Counter : public View {
public:
    void paint(vellum::canvas::Canvas&) override { ++paints; }
    int paints = 0;
};

struct Editor {
    Counter root;
    ComboBox* combo = nullptr;
    std::unique_ptr<PluginViewHost> host;

    // `scale` below 1 gives the editor a design viewport that much larger.
    Editor(bool gpu, float scale) {
        root.set_bounds({0, 0, kWidth / scale, kHeight / scale});
        auto box = std::make_unique<ComboBox>();
        // The host lays the root out, so the field's place has to be part of
        // that layout or it is moved and stretched across the top.
        box->set_position(View::Position::absolute);
        box->set_left(20);
        box->set_top(20);
        box->flex().preferred_width = 160;
        box->flex().preferred_height = 28;
        box->set_bounds({20, 20, 160, 28});
        box->set_items({"One", "Two", "Three"});
        combo = box.get();
        root.add_child(std::move(box));
        PluginViewHost::Options options;
        options.size = {kWidth, kHeight};
        options.use_gpu = gpu;
        options.background_rgb = 0x05070A;
        host = PluginViewHost::create(root, options);
        if (host && scale != 1.0f) host->set_design_viewport(kWidth / scale, kHeight / scale);
    }
    bool ready(bool gpu) const { return host && (!gpu || host->gpu_surface() != nullptr); }
    std::size_t queued() { return root.interaction().overlay_queue.size(); }
};

struct Colour { float r = -1, g = -1, b = -1; };

// A press on the field itself opens the menu, and a second one closes it.
void press_field(ComboBox& combo) {
    MouseEvent press;
    press.position = {80, 14};
    press.is_down = true;
    combo.on_mouse_event(press);
}

// The colour of a frame at a logical point of the host.
Colour colour_at(PluginViewHost& host, float x, float y) {
    const auto png = host.capture_back_buffer_png();
    if (png.empty()) return {};
    NSBitmapImageRep* image = [NSBitmapImageRep
        imageRepWithData:[NSData dataWithBytes:png.data() length:png.size()]];
    if (!image) return {};
    const float scale = static_cast<float>(image.pixelsWide) / kWidth;
    NSColor* colour = [image colorAtX:std::lround(x * scale) y:std::lround(y * scale)];
    return {static_cast<float>(colour.redComponent), static_cast<float>(colour.greenComponent),
            static_cast<float>(colour.blueComponent)};
}

bool differs(Colour a, Colour b) {
    return std::abs(a.r - b.r) + std::abs(a.g - b.g) + std::abs(a.b - b.b) > 0.06f;
}

// Inside the menu's last row, right of its words, at the editor's scale.
Colour menu_pixel(Editor& editor, float scale) {
    return colour_at(*editor.host, 170 * scale, 110 * scale);
}

void drawn_and_gone(bool gpu, float scale) {
    Editor editor(gpu, scale);
    CHECK(editor.ready(gpu));
    if (!editor.ready(gpu)) return;
    const Colour closed = menu_pixel(editor, scale);
    CHECK(closed.r >= 0);
    CHECK(editor.combo->bounds().x == 20 && editor.combo->bounds().y == 20);
    press_field(*editor.combo);
    CHECK(editor.combo->is_open());
    const Colour open = menu_pixel(editor, scale);
    std::printf("  %s scale %.2f: closed %.3f %.3f %.3f, open %.3f %.3f %.3f, queued %zu\n",
                gpu ? "gpu" : "cpu", scale, closed.r, closed.g, closed.b, open.r, open.g, open.b,
                editor.queued());
    CHECK(differs(open, closed));
    CHECK(editor.queued() == 0);
    press_field(*editor.combo);
    CHECK(!editor.combo->is_open());
    CHECK(!differs(menu_pixel(editor, scale), closed));
}

FRAMEWORK_TEST(a_scaled_field_draws_its_menu_at_the_scaled_row_and_picks_it) {
    for (bool gpu : {false, true}) {
        for (float scale : {0.71f, 1.5f}) {
            Editor editor(gpu, 1);
            CHECK(editor.ready(gpu));
            if (!editor.ready(gpu)) return;
            editor.combo->set_transform_origin(0, 0);
            editor.combo->set_scale(scale);
            // The right side of row two, clear of the words and check mark.
            const float x = 20 + 144 * scale;
            const float y = 20 + (30 + 36) * scale;
            const auto before = colour_at(*editor.host, x, y);
            editor.root.simulate_click({20 + 80 * scale, 20 + 14 * scale});
            CHECK(editor.combo->is_open());
            const auto open = colour_at(*editor.host, x, y);
            CHECK(before.r >= 0 && open.r >= 0 && differs(before, open));
            editor.root.simulate_click({x, y});
            CHECK(editor.combo->selected() == 1);
            CHECK(!editor.combo->is_open());
        }
    }
}

FRAMEWORK_TEST(an_open_menu_is_drawn_and_gone_after_closing) {
    for (const bool gpu : {false, true}) {
        drawn_and_gone(gpu, 1.0f);
        drawn_and_gone(gpu, 0.5f);
        drawn_and_gone(gpu, 0.71f);
    }
}

FRAMEWORK_TEST(only_the_editor_that_owns_a_menu_draws_it) {
    for (const bool gpu : {false, true}) {
        Editor first(gpu, 1.0f), second(gpu, 1.0f);
        CHECK(first.ready(gpu) && second.ready(gpu));
        if (!first.ready(gpu) || !second.ready(gpu)) return;
        const Colour closed = menu_pixel(second, 1.0f);
        press_field(*first.combo);
        CHECK(!differs(menu_pixel(second, 1.0f), closed));
        CHECK(differs(menu_pixel(first, 1.0f), closed));
        CHECK(!differs(menu_pixel(second, 1.0f), closed));
        press_field(*first.combo);
    }
}

FRAMEWORK_TEST(the_overlay_queue_does_not_grow_with_frames) {
    for (const bool gpu : {false, true}) {
        Editor editor(gpu, 1.0f);
        CHECK(editor.ready(gpu));
        if (!editor.ready(gpu)) return;
        press_field(*editor.combo);
        for (int i = 0; i < 100; ++i) CHECK(!editor.host->capture_back_buffer_png().empty());
        std::printf("  %s: queued after 100 frames %zu\n", gpu ? "gpu" : "cpu", editor.queued());
        CHECK(editor.queued() == 0);
        press_field(*editor.combo);
    }
}

void run_main_loop_for(double seconds) {
    NSDate* end = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while ([end timeIntervalSinceNow] > 0)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                 beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

NSEvent* mouse(NSEventType type, NSView* view, NSWindow* window, CGFloat x, CGFloat y_from_top) {
    const NSPoint in_view = NSMakePoint(x, view.bounds.size.height - y_from_top);
    return [NSEvent mouseEventWithType:type
                              location:[view convertPoint:in_view toView:nil]
                         modifierFlags:0
                             timestamp:0
                          windowNumber:window.windowNumber
                               context:nil
                           eventNumber:0
                            clickCount:type == NSEventTypeMouseMoved ? 0 : 1
                              pressure:0];
}

// Opening, moving over a row and closing each ask for a frame; an idle editor,
// with its menu open or closed, asks for none.
FRAMEWORK_TEST(a_menu_redraws_on_open_hover_and_close_and_idles_otherwise) {
    for (const bool gpu : {false, true}) {
        Editor editor(gpu, 1.0f);
        CHECK(editor.ready(gpu));
        if (!editor.ready(gpu)) return;
        NSWindow* window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, kWidth, kHeight)
                                                       styleMask:NSWindowStyleMaskBorderless
                                                         backing:NSBackingStoreBuffered
                                                           defer:NO];
        window.releasedWhenClosed = NO;
        NSView* view = (__bridge NSView*)editor.host->native_handle();
        editor.host->attach_to_parent((__bridge void*)window.contentView);
        CHECK(!window.visible);
        run_main_loop_for(0.3);
        auto paints_during = [&](auto&& act) {
            const int before = editor.root.paints;
            act();
            run_main_loop_for(0.3);
            return editor.root.paints - before;
        };
        auto click = [&](CGFloat x, CGFloat y) {
            [view mouseDown:mouse(NSEventTypeLeftMouseDown, view, window, x, y)];
            [view mouseUp:mouse(NSEventTypeLeftMouseUp, view, window, x, y)];
        };
        const int opened = paints_during([&] { click(100, 34); });
        CHECK(editor.combo->is_open());
        const int idle_open = paints_during([] {});
        const int hovered = paints_during(
            [&] { [view mouseMoved:mouse(NSEventTypeMouseMoved, view, window, 100, 86)]; });
        const int closed = paints_during([&] { click(300, 250); });
        CHECK(!editor.combo->is_open());
        const int idle_closed = paints_during([] {});
        std::printf("  %s paints: open %d, idle open %d, hover %d, close %d, idle closed %d\n",
                    gpu ? "gpu" : "cpu", opened, idle_open, hovered, closed, idle_closed);
        CHECK(opened >= 1);
        CHECK(hovered >= 1);
        CHECK(closed >= 1);
        CHECK(idle_open == 0);
        CHECK(idle_closed == 0);
        editor.host->detach();
        editor.host.reset();
        [window close];
    }
}

}  // namespace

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
