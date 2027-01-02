#pragma once

#include <vellum/view/view.hpp>
#include <string>
#include <memory>
#include <functional>
#include <cstdint>

namespace vellum::view {

// How many of SDL's window units one point covers. On Windows and X11 a window
// unit is a pixel, so this is the display's scale (1.5 at 150 %). On macOS and
// Wayland a window unit is a point already and the pixel density has the scale.
inline float sdl_units_per_point(float display_scale, float pixel_density) {
    return display_scale > 0.0f && pixel_density > 0.0f ? display_scale / pixel_density : 1.0f;
}

// SDL3-backed window host for cross-platform standalone UI preview
// Uses SDL3 for window management and input, CoreGraphics/etc for rendering
// Sizes and positions are in points, as in the macOS host.
class SdlWindowHost {
public:
    struct Options {
        std::string title = "Pulp";
        uint32_t width = 400;
        uint32_t height = 300;
        uint32_t min_width = 0;
        uint32_t min_height = 0;
        bool resizable = true;
        uint32_t background_rgb = 0x1E1E2E;
        bool initially_hidden = false;

        Options() = default;
    };

    // Create an SDL3 window hosting the given view tree
    static std::unique_ptr<SdlWindowHost> create(View& root, Options options);

    virtual ~SdlWindowHost() = default;

    virtual void show() = 0;
    virtual void hide() = 0;
    virtual void repaint() = 0;

    // Called once per event-loop iteration before a frame is painted.  The
    // standalone bridge uses this for editor polling and settings updates.
    virtual void set_idle_callback(std::function<void()> cb) = 0;

    virtual void request_content_size(float width, float height) = 0;
    virtual void set_fixed_aspect_ratio(float ratio) = 0;
    virtual void set_design_viewport(float width, float height) = 0;
    // Run the event loop (blocks until window closed)
    virtual void run_event_loop() = 0;

    // Native content-view handle for outbound file drag (mirrors
    // WindowHost::native_content_view_handle). X11 Window id on Linux, HWND on
    // Windows; nullptr where unsupported so the drag degrades to false. The SDL
    // backend overrides this; the default keeps non-drag SDL hosts buildable.
    virtual void* native_content_view_handle() const { return nullptr; }

    // Set close callback
    virtual void set_close_callback(std::function<void()> cb) = 0;

    // Keep optional capabilities at the end of the class so adding one does
    // not change the slots used by existing downstream subclasses.
    virtual bool is_visible() const { return false; }
    virtual void set_resize_callback(std::function<void(uint32_t, uint32_t)> cb) {
        (void)cb;
    }
    virtual uint32_t content_width() const { return 0; }
    virtual uint32_t content_height() const { return 0; }
    virtual float dpi_scale() const { return 1.0f; }
    virtual Size max_dimensions() const { return {1920, 1080}; }
    virtual void set_always_on_top(bool on_top) { (void)on_top; }
    virtual void set_mouse_relative_mode(bool enabled) { (void)enabled; }
    virtual bool is_always_on_top() const { return false; }
    virtual bool is_mouse_relative_mode() const { return false; }
    virtual bool is_valid() const { return false; }

    // Closes the window as its title bar's close button does. The running event
    // loop ends when this is its own window; any other window is hidden. The
    // close callback runs in both cases, once until the window is shown again.
    virtual void request_close() {}
};

} // namespace vellum::view
