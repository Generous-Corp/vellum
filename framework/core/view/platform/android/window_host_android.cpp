#include <vellum/view/android_window_host.hpp>

#include "main_looper.hpp"
#include "touch_router.hpp"

#include <vellum/render/gpu_pass.hpp>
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
#include <exception>
#include <memory>
#include <utility>
#include <vector>

namespace vellum::view {
namespace {

// One MotionEvent, in the surface's pixels.
struct MotionInput {
    int action = 0;
    std::size_t changed = 0;  // the pointer a down or an up is about
    bool cancelled = false;
    std::uint16_t modifiers = 0;
    std::vector<TouchPoint> pointers;
};

// android.view.MotionEvent
constexpr int action_down = 0;
constexpr int action_up = 1;
constexpr int action_move = 2;
constexpr int action_cancel = 3;
constexpr int action_pointer_down = 5;
constexpr int action_pointer_up = 6;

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

    bool attach(const AndroidSurface surface) {
        if (drawing_) {
            runtime::log_error("Android window host: a surface cannot be attached while the tree "
                               "is being drawn; attach it again after the frame");
            return false;
        }
        if (!surface.window || surface.width == 0 || surface.height == 0 ||
            !std::isfinite(surface.density) || surface.density <= 0.0f) {
            runtime::log_error("Android window host: a surface needs a window, a size and a density");
            detach();
            cancel_touches();
            return false;
        }
        if (surface.window != surface_.window) {
            // A finger on the old surface must not click in the new one. Ending its
            // touch runs handlers, which may destroy the host.
            const auto alive = alive_;
            cancel_touches();
            if (!*alive) return false;
            detach();
            ANativeWindow_acquire(surface.window);
            surface_ = surface;
            if (!create_gpu()) {
                detach();
                return false;
            }
        } else {
            surface_ = surface;
            if (gpu_) {
                gpu_->resize(surface.width, surface.height);
                skia_->resize(content_width(), content_height(), surface.density);
            }
        }
        retry_.cancel();
        gpu_restarts_ = 0;
        failure_logged_ = false;
        if (!layout()) return false;
        mark_dirty();
        // The callback may replace itself or destroy the host.
        if (auto callback = resize_callback_) callback(content_width(), content_height());
        return true;
    }

    void detach() {
        retry_.cancel();
        release_gpu();
        if (surface_.window) ANativeWindow_release(surface_.window);
        surface_.window = nullptr;
        frame_pump_.suspend();
    }

    void show() override {
        if (visible_) return;
        // After a throw the next repaint asks for the next frame.
        loop_->start([this] { guard("a frame callback", [this] { on_frame(); }); });
        if (!loop_->is_running()) {
            runtime::log_error("Android window host: show() needs a thread with a Looper, such as "
                               "the app's main thread");
            return;
        }
        visible_ = true;
        gpu_restarts_ = 0;
        failure_logged_ = false;
        frame_pump_.suspend();
        mark_dirty();
    }

    // The app went to the background, where Android frees the memory of whoever
    // holds the most. The caches fill again after show().
    void hide() override {
        visible_ = false;
        retry_.cancel();
        loop_->stop();
        if (skia_) skia_->trim_gpu_resources(render::SkiaSurface::TrimLevel::everything());
        cancel_touches();
    }

    void invalidate_input_state() override { cancel_touches(); }

    /// Ends every touch without a click. Android may never send the rest of a
    /// touch once the surface or the Activity goes away.
    void cancel_touches() {
        if (drawing_) {
            cancel_touches_after_paint_ = true;
            return;
        }
        // A handler that throws ends only its own touch.
        const auto alive = alive_;
        while (*alive && touches_.any_down()) guard("a touch handler", [&] { touches_.cancel_all(); });
    }

    bool touch(MotionInput input) {
        if (!surface_.window || drawing_ || input.changed >= input.pointers.size()) return false;
        float sx = 1, sy = 1, tx = 0, ty = 0;
        if (!design_viewport_transform(sx, sy, tx, ty)) sx = sy = 1, tx = ty = 0;
        for (auto& pointer : input.pointers) {
            pointer.position.x = (pointer.position.x / surface_.density - tx) / sx;
            pointer.position.y = (pointer.position.y / surface_.density - ty) / sy;
        }
        const TouchPoint changed = input.pointers[input.changed];
        const auto alive = alive_;
        guard("a touch handler", [&] {
            switch (input.action) {
            case action_down:
                if (!touches_.cancel_all()) return;
                [[fallthrough]];
            case action_pointer_down:
                touches_.down(changed, input.modifiers);
                return;
            case action_move:
                for (const auto& pointer : input.pointers)
                    if (!touches_.move(pointer, input.modifiers)) return;
                return;
            case action_up:
            case action_pointer_up:
                touches_.up(changed, input.modifiers, input.cancelled);
                return;
            case action_cancel:
                touches_.cancel_all();
                return;
            default:
                return;
            }
        });
        if (*alive) mark_dirty();
        // Also for a touch that reached no view: Android sends nothing more of a
        // touch, later fingers included, when its first event is turned down.
        return true;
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
    // An exception must reach neither the Java frame that sent the input nor the
    // Choreographer. False when `code` threw. Static, as it may destroy the host.
    template <typename Code> static bool guard(const char* what, Code code, bool log = true) {
        try {
            code();
            return true;
        } catch (const std::exception& error) {
            if (log) runtime::log_error("Android window host: {} threw: {}", what, error.what());
        } catch (...) {
            if (log) runtime::log_error("Android window host: {} threw", what);
        }
        return false;
    }

    float width() const { return static_cast<float>(surface_.width) / surface_.density; }
    float height() const { return static_cast<float>(surface_.height) / surface_.density; }
    std::uint32_t content_width() const { return static_cast<std::uint32_t>(std::lround(width())); }
    std::uint32_t content_height() const { return static_cast<std::uint32_t>(std::lround(height())); }

    bool gpu_lost() const {
        return !gpu_ || gpu_device_.is_lost();  // without a GPU, the last restart failed
    }

    // Android allows one GPU surface for a window, so the old one goes first.
    void restart_gpu() {
        ++gpu_restarts_;
        frames_since_restart_ = 0;
        release_gpu();
        if (!create_gpu()) release_gpu();
    }

    void release_gpu() {
        gpu_device_ = {};
        skia_.reset();
        gpu_.reset();
    }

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
        auto device = render::GpuDevice::from_surface(*gpu_);
        if (!device) {
            runtime::log_error("Android window host: the GPU failed as it started: {}",
                               device.error().message);
            return false;
        }
        gpu_device_ = std::move(device).value();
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
        if (!visible_ || !surface_.window) return;
        const auto alive = alive_;
        if (idle_callback_) {
            const auto idle = idle_callback_;
            idle();
            if (!*alive || !visible_ || !surface_.window) return;
        }
        const auto now = std::chrono::steady_clock::now();
        const auto tick = begin_host_frame(
            &root_, frame_clock_, frame_pump_,
            std::chrono::duration<double>(now.time_since_epoch()).count(), needs_repaint_);
        if (tick.should_render) advance_host_frame(&root_, frame_clock_, tick.dt);
        if (!*alive || !visible_ || !surface_.window) return;

        // A failed frame is tried again after a delay, a few times, not at every vsync.
        // A lost GPU is started again only then, so a GPU that keeps failing costs a
        // few starts and not one for every frame of an animation.
        const bool retrying = retry_.pending();
        if (retrying ? retry_.take_due(now) : needs_repaint_ || tick.animating) {
            needs_repaint_ = false;
            if (retrying && gpu_restarts_ < render::FrameRetry::limit && gpu_lost()) restart_gpu();
            draw([](render::SkiaSurface&) {});
            if (!*alive) return;
            retry_.finish(last_outcome_, now);
            if (render::frame_reached_output(last_outcome_)) {
                failure_logged_ = false;
                // A View that hangs the GPU is reported only after its frame counted as
                // shown, so one frame does not prove that a restarted GPU works.
                if (gpu_restarts_ != 0 && ++frames_since_restart_ >= kFramesToTrustGpu)
                    gpu_restarts_ = 0;
            } else if (!retry_.pending() && !failure_logged_) {
                failure_logged_ = true;
                const bool lost = gpu_lost();
                runtime::log_error("Android window host: the window is not being drawn; {} tries again",
                                   lost ? "the GPU was lost, and show() or a surface change"
                                        : "the next repaint or surface change");
                if (lost) release_gpu();  // an animation would go on drawing to it
            }
        }
        if (needs_repaint_ || retry_.pending() || tick.continuous || idle_callback_)
            loop_->request_frame();
        else
            frame_pump_.note_frame_skipped();
    }

    // Marks the time a frame's canvas is open, also when a View throws or destroys the host.
    class Drawing {
    public:
        explicit Drawing(AndroidWindowHost& host) : host_(host), alive_(host.alive_) {
            host_.drawing_ = true;
        }
        ~Drawing() {
            if (*alive_) host_.drawing_ = false;
        }
        Drawing(const Drawing&) = delete;
        Drawing& operator=(const Drawing&) = delete;

    private:
        AndroidWindowHost& host_;
        std::shared_ptr<bool> alive_;
    };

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
        bool painted = false;
        if (canvas) {
            {
                const Drawing drawing(*this);
                // An animation that throws at every vsync is logged only until the retries end.
                painted = guard("painting", [&] { paint(*canvas); }, !failure_logged_);
            }
            if (!*alive) return;
            if (std::exchange(cancel_touches_after_paint_, false)) {
                cancel_touches();
                if (!*alive) return;
            }
            if (skia_ != skia) return;
        }
        auto submitted = canvas ? skia->end_frame() : skia->last_frame_outcome();
        // Half a frame is closed like any other, but never shown or captured.
        if (canvas && !painted) submitted = render::FrameOutcome::failed;
        if (painted) capture(*skia);
        last_outcome_ = skia->present_frame(*gpu, submitted);
        // Dawn takes work for a lost GPU without an error, and shows nothing.
        if (gpu_lost()) last_outcome_ = render::FrameOutcome::failed;
        if (render::settle_frame(last_outcome_).retire_damage) clear_pending_dirty();
        // A View that hides the host while it paints is too early for hide() to do this.
        if (!visible_) skia->trim_gpu_resources(render::SkiaSurface::TrimLevel::everything());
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
    bool cancel_touches_after_paint_ = false;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    std::unique_ptr<render::RenderLoop> loop_ = render::RenderLoop::create();
    std::shared_ptr<render::GpuSurface> gpu_;
    std::shared_ptr<render::SkiaSurface> skia_;
    render::GpuDevice gpu_device_;  // goes before gpu_
    render::FrameRetry retry_;
    static constexpr unsigned kFramesToTrustGpu = 120;
    unsigned gpu_restarts_ = 0;
    unsigned frames_since_restart_ = 0;
    render::FrameOutcome last_outcome_ = render::FrameOutcome::failed;
    ResizeCallback resize_callback_;
    std::function<void()> idle_callback_;
    std::function<void()> close_callback_;
    TouchRouter touches_{root_};
    // A callback may destroy the host.
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

AndroidWindowHost* android_host(WindowHost& host, const char* call) {
    auto* android = dynamic_cast<AndroidWindowHost*>(&host);
    if (!android)
        runtime::log_error("{}: this WindowHost was not made by install_android_window_host()", call);
    return android;
}

// Reads the event through Java: AMotionEvent_fromJava needs API 31.
bool read_motion(JNIEnv* env, jobject event, MotionInput& input) {
    struct Methods {
        jmethodID action, index, count, id, x, y, pressure, tool, meta, flags;
    };
    static const Methods methods = [env] {
        jclass type = env->FindClass("android/view/MotionEvent");
        const auto method = [&](const char* name, const char* signature) {
            return env->GetMethodID(type, name, signature);
        };
        Methods found{method("getActionMasked", "()I"), method("getActionIndex", "()I"),
                      method("getPointerCount", "()I"), method("getPointerId", "(I)I"),
                      method("getX", "(I)F"),           method("getY", "(I)F"),
                      method("getPressure", "(I)F"),    method("getToolType", "(I)I"),
                      method("getMetaState", "()I"),    method("getFlags", "()I")};
        env->DeleteLocalRef(type);
        return found;
    }();
    input.action = env->CallIntMethod(event, methods.action);
    input.changed = static_cast<std::size_t>(env->CallIntMethod(event, methods.index));
    constexpr jint flag_canceled = 0x20;
    input.cancelled = (env->CallIntMethod(event, methods.flags) & flag_canceled) != 0;
    const jint meta = env->CallIntMethod(event, methods.meta);
    if (meta & 0x1) input.modifiers |= kModShift;
    if (meta & 0x2) input.modifiers |= kModAlt;
    if (meta & 0x1000) input.modifiers |= kModCtrl;
    if (meta & 0x10000) input.modifiers |= kModMeta;
    const jint count = env->CallIntMethod(event, methods.count);
    for (jint i = 0; i < count; ++i) {
        const jint tool = env->CallIntMethod(event, methods.tool, i);
        constexpr jint stylus = 2, mouse = 3, eraser = 4;
        input.pointers.push_back(
            {.id = env->CallIntMethod(event, methods.id, i),
             .position = {env->CallFloatMethod(event, methods.x, i),
                          env->CallFloatMethod(event, methods.y, i)},
             .type = tool == stylus || tool == eraser ? PointerType::pen
                     : tool == mouse                  ? PointerType::mouse
                                                      : PointerType::touch,
             .pressure = env->CallFloatMethod(event, methods.pressure, i)});
    }
    return !env->ExceptionCheck();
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
            MainLooperQueue::install();
            return std::make_unique<AndroidWindowHost>(root, options);
        });
    return true;
}

bool attach_android_surface(WindowHost& host, const AndroidSurface& surface) {
    auto* android = android_host(host, "attach_android_surface");
    return android && android->attach(surface);
}

void detach_android_surface(WindowHost& host) {
    if (auto* android = android_host(host, "detach_android_surface")) {
        android->detach();
        android->cancel_touches();
    }
}

bool dispatch_android_touch(WindowHost& host, JNIEnv* env, jobject motion_event) {
    auto* android = android_host(host, "dispatch_android_touch");
    if (!android) return false;
    MotionInput input;
    if (!env || !motion_event || !read_motion(env, motion_event, input)) {
        runtime::log_error("dispatch_android_touch: the MotionEvent could not be read");
        return false;
    }
    return android->touch(std::move(input));
}

} // namespace vellum::view
