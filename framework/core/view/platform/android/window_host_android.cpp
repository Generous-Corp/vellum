#include <vellum/view/android_window_host.hpp>

#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/headless_surface.hpp>
#include <vellum/render/render_loop.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/window_host.hpp>

#include <gpu_runtime/dawn_native_bootstrap.hpp>

#include <android/native_window.h>

#include <chrono>
#include <cmath>
#include <memory>
#include <utility>

namespace vellum::view {
namespace {

class AndroidWindowHost final : public WindowHost {
public:
    AndroidWindowHost(View& root, const WindowOptions& options)
        : root_(root), background_rgb_(options.background_rgb) {
        root_.set_frame_clock(&frame_clock_);
    }

    ~AndroidWindowHost() override {
        *alive_ = false;
        loop_->stop();
        detach();
        root_.set_frame_clock(nullptr);
        root_.set_window_host(nullptr);
    }

    bool attach(const AndroidSurface& surface) {
        if (drawing_) {
            runtime::log_error("Android window host: a surface cannot be attached while the tree "
                               "is being drawn; attach it again after the frame");
            return false;
        }
        if (!surface.window || surface.width == 0 || surface.height == 0 ||
            !std::isfinite(surface.density) || surface.density <= 0.0f) {
            runtime::log_error("Android window host: a surface needs a window, a size and a density");
            detach();
            return false;
        }
        if (surface.window != surface_.window) {
            detach();
            ANativeWindow_acquire(surface.window);
            surface_ = surface;
            if (!create_gpu()) {
                detach();
                return false;
            }
        } else {
            surface_ = surface;
            gpu_->resize(surface.width, surface.height);
            skia_->resize(content_width(), content_height(), surface.density);
        }
        retry_.cancel();
        failure_logged_ = false;
        if (!layout()) return false;
        mark_dirty();
        // The callback may replace itself or destroy the host.
        if (auto callback = resize_callback_) callback(content_width(), content_height());
        return true;
    }

    void detach() {
        retry_.cancel();
        skia_.reset();
        gpu_.reset();
        if (surface_.window) ANativeWindow_release(surface_.window);
        surface_.window = nullptr;
        frame_pump_.suspend();
    }

    void show() override {
        if (visible_) return;
        loop_->start([this] { on_frame(); });
        if (!loop_->is_running()) {
            runtime::log_error("Android window host: show() needs a thread with a Looper, such as "
                               "the app's main thread");
            return;
        }
        visible_ = true;
        frame_pump_.suspend();
        mark_dirty();
    }

    void hide() override {
        visible_ = false;
        retry_.cancel();
        loop_->stop();
    }

    bool is_visible() const override { return visible_; }

    void repaint() override {
        needs_repaint_ = true;
        loop_->request_frame();
    }

    ContentSize get_content_size() const override { return {content_width(), content_height()}; }
    float dpi_scale() const override { return surface_.density; }
    render::GpuSurface* gpu_surface() const override { return gpu_.get(); }

    double gpu_render_time_ms() const override { return skia_ ? skia_->gpu_render_time_ms() : 0.0; }
    bool gpu_render_timing_available() const override {
        return skia_ && skia_->gpu_render_timing_available();
    }

    bool supports_gpu_submission_evidence() const override { return true; }
    bool last_frame_gpu_submission_observed() const override {
        return last_outcome_ == render::FrameOutcome::presented;
    }

    bool supports_back_buffer_capture() const override { return true; }
    std::vector<uint8_t> capture_back_buffer_png() override {
        std::vector<uint8_t> pixels;
        std::uint32_t width = 0, height = 0;
        bool captured = false;
        draw([&](render::SkiaSurface& skia) {
            captured = skia.read_current_rgba(pixels, width, height);
        });
        // The pixels of a rejected frame are blank or an earlier frame's.
        if (!captured || last_outcome_ == render::FrameOutcome::failed) return {};
        return render::HeadlessSurface::encode_png({std::move(pixels), width, height});
    }
    std::vector<uint8_t> capture_png() override { return capture_back_buffer_png(); }

    void set_design_viewport(float width, float height) override {
        design_width_ = width;
        design_height_ = height;
        if (!layout()) return;
        mark_dirty();
    }

    bool design_viewport_transform(float& sx, float& sy, float& tx, float& ty) const override {
        return compute_design_viewport_transform(width(), height(), design_width_, design_height_,
                                                 sx, sy, tx, ty);
    }

    void set_resize_callback(ResizeCallback callback) override {
        resize_callback_ = std::move(callback);
    }

    // Runs at every vsync while the host is visible and has a surface.
    void set_idle_callback(std::function<void()> callback) override {
        idle_callback_ = std::move(callback);
        if (idle_callback_) loop_->request_frame();
    }

    // The app owns its Activity, so closing is only a request to it.
    void set_close_callback(std::function<void()> callback) override {
        close_callback_ = std::move(callback);
    }
    void request_close() override {
        if (auto callback = close_callback_) callback();
    }

    bool event_loop_blocks_until_close() const override { return false; }
    void run_event_loop() override {
        runtime::log_error("Android window host: run_event_loop() does nothing, because Android runs "
                           "the event loop. Use show() and hide().");
    }

private:
    float width() const { return static_cast<float>(surface_.width) / surface_.density; }
    float height() const { return static_cast<float>(surface_.height) / surface_.density; }
    std::uint32_t content_width() const { return static_cast<std::uint32_t>(std::lround(width())); }
    std::uint32_t content_height() const { return static_cast<std::uint32_t>(std::lround(height())); }

    bool create_gpu() {
        gpu_ = render::GpuSurface::create_dawn();
        render::GpuSurface::Config config;
        config.width = surface_.width;
        config.height = surface_.height;
        config.native_surface_handle = surface_.window;
        if (!gpu_ || !gpu_->initialize(config)) {
            runtime::log_error("Android window host: the GPU could not use the app's surface");
            return false;
        }
        render::SkiaSurface::Config skia;
        skia.width = content_width();
        skia.height = content_height();
        skia.scale_factor = surface_.density;
        skia_ = render::SkiaSurface::create(*gpu_, skia);
        if (skia_ && skia_->is_available()) return true;
        runtime::log_error("Android window host: Skia could not draw to the app's surface");
        return false;
    }

    // Runs the app's layout code. False when that destroyed the host.
    [[nodiscard]] bool layout() {
        if (!surface_.window) return true;
        const auto alive = alive_;
        View& root = root_;
        float sx, sy, tx, ty;
        if (design_viewport_transform(sx, sy, tx, ty))
            root.set_bounds({0, 0, design_width_, design_height_});
        else
            root.set_bounds({0, 0, width(), height()});
        if (!*alive) return false;
        root.layout_children();
        return *alive;
    }

    void on_frame() {
        if (!visible_ || !skia_) return;
        const auto alive = alive_;
        if (idle_callback_) {
            const auto idle = idle_callback_;
            idle();
            if (!*alive || !visible_ || !skia_) return;
        }
        const auto now = std::chrono::steady_clock::now();
        const auto tick = begin_host_frame(
            &root_, frame_clock_, frame_pump_,
            std::chrono::duration<double>(now.time_since_epoch()).count(), needs_repaint_);
        if (tick.should_render) advance_host_frame(&root_, frame_clock_, tick.dt);
        if (!*alive || !visible_ || !skia_) return;

        // A failed frame is tried again after a delay, a few times, not at every vsync.
        if (retry_.pending() ? retry_.take_due(now) : needs_repaint_ || tick.animating) {
            needs_repaint_ = false;
            draw([](render::SkiaSurface&) {});
            if (!*alive) return;
            retry_.finish(last_outcome_, now);
            if (render::frame_reached_output(last_outcome_)) {
                failure_logged_ = false;
            } else if (!retry_.pending() && !failure_logged_) {
                failure_logged_ = true;
                runtime::log_error("Android window host: the window is not being drawn; the next "
                                   "repaint or surface change tries again");
            }
        }
        if (needs_repaint_ || retry_.pending() || tick.continuous || idle_callback_)
            loop_->request_frame();
        else
            frame_pump_.note_frame_skipped();
    }

    template <typename Capture> void draw(Capture capture) {
        last_outcome_ = render::FrameOutcome::failed;
        if (drawing_ || !skia_) return;
        // A View may detach the surface or destroy the host while it paints. The
        // frame is then dropped: nothing is submitted, and these release the GPU.
        const auto alive = alive_;
        const auto gpu = gpu_;
        const auto skia = skia_;
        if (!gpu->begin_frame()) return;
        auto* canvas = skia->begin_frame();
        if (canvas) {
            drawing_ = true;
            paint(*canvas);
            if (!*alive) return;
            drawing_ = false;
            if (skia_ != skia) return;
        }
        const auto submitted = canvas ? skia->end_frame() : skia->last_frame_outcome();
        if (canvas) capture(*skia);
        last_outcome_ = skia->present_frame(*gpu, submitted);
        if (render::settle_frame(last_outcome_).retire_damage) clear_pending_dirty();
    }

    void paint(canvas::Canvas& canvas) {
        if (!layout()) return;
        canvas.set_fill_color(canvas::Color::hex(background_rgb_));
        canvas.fill_rect(0, 0, width(), height());
        const int saved = canvas.save_count();
        canvas.save();
        float sx, sy, tx, ty;
        if (design_viewport_transform(sx, sy, tx, ty)) {
            canvas.translate(tx, ty);
            canvas.scale(sx, sy);
        }
        View& root = root_;  // painting may destroy this host
        root.paint_all(canvas);
        View::paint_overlays(canvas, &root);
        canvas.restore_to_count(saved);
    }

    View& root_;
    std::uint32_t background_rgb_;
    AndroidSurface surface_;
    bool visible_ = false;
    bool needs_repaint_ = true;
    bool drawing_ = false;
    bool failure_logged_ = false;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    std::unique_ptr<render::RenderLoop> loop_ = render::RenderLoop::create();
    std::shared_ptr<render::GpuSurface> gpu_;
    std::shared_ptr<render::SkiaSurface> skia_;
    render::FrameRetry retry_;
    render::FrameOutcome last_outcome_ = render::FrameOutcome::failed;
    ResizeCallback resize_callback_;
    std::function<void()> idle_callback_;
    std::function<void()> close_callback_;
    // A callback may destroy the host.
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

AndroidWindowHost* android_host(WindowHost& host, const char* call) {
    auto* android = dynamic_cast<AndroidWindowHost*>(&host);
    if (!android)
        runtime::log_error("{}: this WindowHost was not made by install_android_window_host()", call);
    return android;
}

} // namespace

bool install_android_window_host(std::string* error) {
    std::string reason;
    if (!gpu_runtime::dawn_bootstrap_is_registered() &&
        !gpu_runtime::register_native_dawn_bootstrap({}, &reason)) {
        runtime::log_error("install_android_window_host: {}", reason);
        if (error) *error = std::move(reason);
        return false;
    }
    if (!WindowHost::has_factory())
        WindowHost::set_factory([](View& root, const WindowOptions& options) {
            return std::make_unique<AndroidWindowHost>(root, options);
        });
    return true;
}

bool attach_android_surface(WindowHost& host, const AndroidSurface& surface) {
    auto* android = android_host(host, "attach_android_surface");
    return android && android->attach(surface);
}

void detach_android_surface(WindowHost& host) {
    if (auto* android = android_host(host, "detach_android_surface")) android->detach();
}

} // namespace vellum::view
