#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/window_host.hpp>
#include <vellum/render/gpu_proc_installer.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/render/skia_surface.hpp>
#include "include/core/SkMilestone.h"

#include <X11/Xlib.h>

#include "x11_resize_echo.hpp"

#include <algorithm>
#include <cstdint>
#include <memory>
#include <string>

namespace vellum::view::detail {
namespace {

class X11PluginViewHost final : public PluginViewHost {
public:
    X11PluginViewHost(View& root, const Options& options)
        : root_(root), size_(options.size), background_rgb_(options.background_rgb) {
        mark_gpu_surface_pending();
        display_ = XOpenDisplay(nullptr);
        if (!display_) {
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }

        window_ = XCreateSimpleWindow(display_, DefaultRootWindow(display_), 0, 0,
                                      size_.width, size_.height, 0, 0, background_rgb_);
        if (!window_) {
            XCloseDisplay(display_);
            display_ = nullptr;
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }
        XSelectInput(display_, window_, ExposureMask | StructureNotifyMask);
        XSetWindowBackground(display_, window_, background_rgb_);

        std::string proc_error;
        if (!render::ensure_editor_dawn_procs(&proc_error))
            runtime::log_error("Plug-in editor: no GPU painting, Dawn is not available: {}",
                               proc_error);
        else
            gpu_ = render::GpuSurface::create_dawn();
        if (gpu_) {
            render::GpuSurface::Config config;
            config.width = size_.width;
            config.height = size_.height;
            config.vsync = options.present_policy == PresentPolicy::vsync;
            render::GpuSurface::X11NativeHandle native{display_, window_};
            config.native_surface_handle = &native;
            if (gpu_->initialize(config)) {
                render::SkiaSurface::Config skia_config;
                skia_config.width = size_.width;
                skia_config.height = size_.height;
                skia_config.scale_factor = scale_factor_;
                skia_ = render::SkiaSurface::create(*gpu_, skia_config);
            }
        }
        if (gpu_ && skia_ && skia_->is_available()) {
            gpu_ready_ = true;
            publish_gpu_surface(gpu_.get(), GpuSurfaceState::ready);
        } else {
            if (proc_error.empty())
                runtime::log_error("Plug-in editor: no GPU painting, {}",
                                   !gpu_   ? "this build has no Dawn device"
                                   : !skia_ ? "the X11 surface did not initialize or Skia "
                                              "could not draw on it"
                                            : "Skia could not draw on the surface");
            invalidate_gpu_surface();
            skia_.reset();
            gpu_.reset();
        }
    }

    ~X11PluginViewHost() override {
#if SK_MILESTONE >= 160
        retry_.cancel();
#endif
        if (display_ && window_) {
            XUnmapWindow(display_, window_);
            XDestroyWindow(display_, window_);
            XSync(display_, False);
        }
        invalidate_gpu_surface();
        skia_.reset();
        gpu_.reset();
        if (display_) XCloseDisplay(display_);
    }

    NativeViewHandle native_handle() override {
        return reinterpret_cast<void*>(static_cast<uintptr_t>(window_));
    }

    void attach_to_parent(NativeViewHandle parent) override {
        if (!display_ || !window_ || !parent) return;
        const Window parent_window = static_cast<Window>(reinterpret_cast<uintptr_t>(parent));
        XReparentWindow(display_, window_, parent_window, 0, 0);
        XMapWindow(display_, window_);
        XFlush(display_);
        attached_ = true;
        repaint();
    }

    bool is_attached() const noexcept override { return attached_; }

    void detach() override {
#if SK_MILESTONE >= 160
        retry_.cancel();
#endif
        if (!display_ || !window_ || !attached_) return;
        XUnmapWindow(display_, window_);
        XReparentWindow(display_, window_, DefaultRootWindow(display_), 0, 0);
        XFlush(display_);
        attached_ = false;
    }

    void repaint() override {
        if (display_ && window_) XClearArea(display_, window_, 0, 0, 0, 0, True);
    }

    void set_size(uint32_t width, uint32_t height) override {
        size_ = {width, height};
        if (display_ && window_) {
            resize_echo_.note_self_resize(XNextRequest(display_));
            XResizeWindow(display_, window_, width, height);
        }
        resize_surfaces();
        repaint();
    }

    Size get_size() const override { return size_; }

    void set_design_viewport(float width, float height) override {
        design_width_ = width;
        design_height_ = height;
        root_.set_bounds(has_design_viewport()
            ? Rect{0, 0, design_width_, design_height_}
            : Rect{0, 0, static_cast<float>(size_.width), static_cast<float>(size_.height)});
        root_.layout_children_if_needed();
        repaint();
    }

    void set_design_viewport_top_align(bool top_align) override {
        design_top_align_ = top_align;
        repaint();
    }

    Point window_to_root_point(Point point) const override {
        return WindowHost::design_viewport_window_to_root(
            point, size_.width, size_.height, design_width_, design_height_, design_top_align_);
    }

    bool design_viewport_transform(float& sx, float& sy, float& tx, float& ty) const override {
        return WindowHost::compute_design_viewport_transform(
            size_.width, size_.height, design_width_, design_height_, sx, sy, tx, ty,
            design_top_align_);
    }

    bool is_gpu_backed() const override { return gpu_ready_; }
    render::GpuSurface* gpu_surface() const override { return gpu_.get(); }
    bool present_first_frame() override { return paint(); }

    void set_scale_factor(float scale) override {
        if (scale <= 0.0f) return;
        scale_factor_ = scale;
        resize_surfaces();
        repaint();
    }

    float scale_factor() const override { return scale_factor_; }

    void advance_frame(double) override {
        // Format-owned UI timers service recovery even when X has no events.
        pump_x_events();
    }

    void pump_x_events() override {
        if (!display_) return;
        while (XPending(display_)) {
            XEvent event{};
            XNextEvent(display_, &event);
            if (event.type == Expose && event.xexpose.count == 0) {
                paint();
            } else if (event.type == ConfigureNotify) {
                // An echo of an earlier set_size() must not undo a later one.
                if (resize_echo_.is_stale(event.xconfigure.serial)) continue;
                const auto width = static_cast<uint32_t>(std::max(0, event.xconfigure.width));
                const auto height = static_cast<uint32_t>(std::max(0, event.xconfigure.height));
                if (width != size_.width || height != size_.height) {
                    size_ = {width, height};
                    resize_surfaces();
                    if (resize_callback_) resize_callback_(width, height);
                }
            }
        }
#if SK_MILESTONE >= 160
        if (!attached_) retry_.cancel();
        else if (retry_.take_due(render::FrameRetry::Clock::now())) paint();
#endif
    }

    void set_resize_callback(std::function<void(uint32_t, uint32_t)> callback) override {
        resize_callback_ = std::move(callback);
    }

private:
    bool has_design_viewport() const {
        return design_width_ > 0.0f && design_height_ > 0.0f;
    }

    bool paint() {
#if SK_MILESTONE >= 160
        if (retry_.pending()) return false;
        // Seed from this attempt, never from a previous Skia frame.
        attempt_outcome_ = render::FrameOutcome::failed;
        const bool reached_output = paint_once();
        if (is_attached()) retry_.finish(attempt_outcome_, render::FrameRetry::Clock::now());
        return reached_output;
    }

    bool paint_once() {
#endif
        if (!gpu_ready_ || !gpu_->begin_frame()) return false;
        auto* canvas = skia_->begin_frame();
        if (!canvas) {
#if SK_MILESTONE >= 160
            // Settle through the surface so the unwrapped drawable is
            // discarded and recovered, not presented as ready.
            attempt_outcome_ =
                skia_->present_frame(*gpu_, skia_->last_frame_outcome());
#else
            gpu_->end_frame();
#endif
            return false;
        }
        canvas->set_fill_color(canvas::Color::hex(background_rgb_));
        canvas->fill_rect(0, 0, size_.width, size_.height);
        if (root_presentation_allowed()) {
            float sx, sy, tx, ty;
            if (design_viewport_transform(sx, sy, tx, ty)) {
                root_.set_bounds({0, 0, design_width_, design_height_});
                root_.layout_children_if_needed();
                const int saved = canvas->save_count();
                canvas->save();
                canvas->translate(tx, ty);
                canvas->scale(sx, sy);
                root_.paint_all(*canvas);
                canvas->restore_to_count(saved);
            } else {
                root_.paint_all(*canvas);
            }
        }
        const auto outcome = skia_->present_frame(*gpu_, skia_->end_frame());
#if SK_MILESTONE >= 160
        attempt_outcome_ = outcome;
#endif
#if SK_MILESTONE >= 160
        if (render::frame_reached_output(outcome))
#endif
            clear_pending_dirty();
        return render::frame_reached_output(outcome);
    }

    void resize_surfaces() {
        if (!gpu_) return;
        gpu_->resize(static_cast<uint32_t>(size_.width * scale_factor_),
                     static_cast<uint32_t>(size_.height * scale_factor_));
        if (skia_) skia_->resize(size_.width, size_.height, scale_factor_);
    }

#if SK_MILESTONE >= 160
    render::FrameRetry retry_;
    render::FrameOutcome attempt_outcome_ = render::FrameOutcome::failed;
#endif
    View& root_;
    Display* display_ = nullptr;
    X11ResizeEcho resize_echo_;
    Window window_ = 0;
    Size size_{};
    uint32_t background_rgb_ = kEditorHostClearRgb;
    bool attached_ = false;
    bool gpu_ready_ = false;
    float scale_factor_ = 1.0f;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    bool design_top_align_ = false;
    std::function<void(uint32_t, uint32_t)> resize_callback_;
    std::unique_ptr<render::GpuSurface> gpu_;
    std::unique_ptr<render::SkiaSurface> skia_;
};

}  // namespace

std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(
    View& root, const PluginViewHost::Options& options) {
    return std::make_unique<X11PluginViewHost>(root, options);
}

}  // namespace vellum::view::detail
