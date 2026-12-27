// SkiaSurface for the browser: Ganesh on a WebGL2 context.
//
// There is no GpuSurface. The WebGL context is the device, and the browser
// shows the <canvas> once the current task returns, so end_frame() only
// submits. WebGL2 has no timestamp query, so render timing is unavailable.
//
// One surface per canvas: a second one on the same canvas would share its WebGL
// context. A page may hold several surfaces, each with its own context, and Skia
// issues its calls to whichever is current. Everything that frees or creates
// GPU objects therefore runs after make_current(); resize() and the raster
// policy only record what the next begin_frame() must do.

#include <vellum/render/skia_surface.hpp>

#include <vellum/canvas/image_file_cache.hpp>
#include <vellum/canvas/skia_canvas.hpp>
#include <vellum/canvas/skia_text_raster_policy.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/runtime/trace.hpp>

#include <GLES3/gl3.h>
#include <emscripten/html5.h>
#include <emscripten/html5_webgl.h>

#include "include/core/SkCanvas.h"
#include "include/core/SkColorSpace.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkPixmap.h"
#include "include/core/SkSurface.h"
#include "include/core/SkSurfaceProps.h"
#include "include/gpu/ganesh/GrBackendSurface.h"
#include "include/gpu/ganesh/GrContextOptions.h"
#include "include/gpu/ganesh/GrDirectContext.h"
#include "include/gpu/ganesh/SkSurfaceGanesh.h"
#include "include/gpu/ganesh/gl/GrGLBackendSurface.h"
#include "include/gpu/ganesh/gl/GrGLDirectContext.h"
#include "include/gpu/ganesh/gl/GrGLInterface.h"
#include "include/gpu/ganesh/gl/GrGLMakeWebGLInterface.h"
#include "include/gpu/ganesh/gl/GrGLTypes.h"

#include <algorithm>
#include <memory>
#include <optional>
#include <string>
#include <utility>

namespace vellum::render {

struct SkiaSurfaceWebTest;

class SkiaSurfaceWeb final : public SkiaSurface {
public:
    SkiaSurfaceWeb(std::string selector, const WebGlConfig& config)
        : selector_(std::move(selector)), width_(config.width), height_(config.height),
          scale_(config.scale_factor), text_raster_policy_(config.text_raster_policy) {}

    ~SkiaSurfaceWeb() override {
        if (gl_context_ <= 0)
            return;
        // First: an event delivered later would call into freed memory.
        emscripten_set_webglcontextlost_callback(selector_.c_str(), nullptr, EM_FALSE, nullptr);
        emscripten_set_webglcontextrestored_callback(selector_.c_str(), nullptr, EM_FALSE, nullptr);
        if (make_current() && context_ && !abandoned()) {
            clear_context_resources();
            context_->releaseResourcesAndAbandonContext();
            context_.reset();
        }
        drop_context();
        emscripten_webgl_destroy_context(gl_context_);
    }

    bool init() {
        EmscriptenWebGLContextAttributes attributes{};
        emscripten_webgl_init_context_attributes(&attributes);
        attributes.majorVersion = 2;
        attributes.minorVersion = 0;
        attributes.alpha = EM_TRUE;
        attributes.premultipliedAlpha = EM_TRUE;
        attributes.depth = EM_FALSE;
        attributes.stencil = EM_TRUE;
        // Skia antialiases its own drawing.
        attributes.antialias = EM_FALSE;
        // read_current_rgba() may run after the browser has shown the frame,
        // when it could otherwise have cleared the buffer.
        attributes.preserveDrawingBuffer = EM_TRUE;

        gl_context_ = emscripten_webgl_create_context(selector_.c_str(), &attributes);
        if (gl_context_ <= 0) {
            runtime::log_error("SkiaSurface: no WebGL2 context for '{}'", selector_);
            return false;
        }
        emscripten_set_webglcontextlost_callback(selector_.c_str(), this, EM_FALSE, &on_lost);
        emscripten_set_webglcontextrestored_callback(selector_.c_str(), this, EM_FALSE,
                                                     &on_restored);
        if (!make_current() || !rebuild_context()) {
            runtime::log_error("SkiaSurface: Skia cannot use the WebGL2 context of '{}'",
                               selector_);
            return false;
        }
        return true;
    }

    canvas::Canvas* begin_frame() override {
        frame_open_ = false;
        // Until a canvas is handed out, this attempt has reached nothing.
        last_outcome_ = FrameOutcome::recreate;
        if (!make_current())
            return nullptr;
        if ((!context_ || abandoned()) && !rebuild_context())
            return nullptr;
        apply_pending_changes();

        // Images this frame draws are kept for it even past the byte budget.
        canvas::ImageFileCache::instance().begin_frame(context_.get());

        // 0 is the canvas element's own framebuffer.
        GrGLFramebufferInfo framebuffer{};
        framebuffer.fFBOID = 0;
        framebuffer.fFormat = GL_RGBA8;
        const auto target = GrBackendRenderTargets::MakeGL(
            pixel_width(), pixel_height(), /*sampleCnt=*/0, /*stencilBits=*/8, framebuffer);
        const SkSurfaceProps props = canvas::surface_props_for(text_raster_policy_);
        frame_surface_ = SkSurfaces::WrapBackendRenderTarget(
            context_.get(), target, kBottomLeft_GrSurfaceOrigin, kRGBA_8888_SkColorType,
            SkColorSpace::MakeSRGB(), &props);
        if (!frame_surface_ || !is_available()) {
            runtime::log_warn("SkiaSurface: the canvas framebuffer could not be wrapped");
            return nullptr;
        }

        SkCanvas* canvas = frame_surface_->getCanvas();
        canvas->scale(scale_, scale_);
        canvas_ = std::make_unique<canvas::SkiaCanvas>(canvas, /*recorder=*/nullptr,
                                                       retained_layers_);
        canvas_->set_gpu_upload_context(context_.get());
        idle_trim_.note_frame(GpuIdleTrimSchedule::Clock::now());
        frame_open_ = true;
        return canvas_.get();
    }

    FrameOutcome end_frame() override {
        PULP_TRACE_SCOPE_NAMED("gpu", "gpu_submit");
        if (!std::exchange(frame_open_, false))
            return last_outcome_;
        canvas_.reset();
        if (!make_current() || !is_available())
            return last_outcome_ = FrameOutcome::recreate;
        const bool submitted = submit();
        if (!is_available())
            return last_outcome_ = FrameOutcome::recreate;
        if (!submitted)
            return last_outcome_ = FrameOutcome::failed;

        const auto now = GpuIdleTrimSchedule::Clock::now();
        if (const auto age = idle_trim_.unused_age(now); age && idle_trim_.due(now))
            trim_gpu_resources(TrimLevel::unused_for(*age));
        return last_outcome_ = FrameOutcome::presented;
    }

    FrameOutcome last_frame_outcome() const override { return last_outcome_; }
    bool has_presentable_target() const override { return true; }

    void resize(uint32_t width, uint32_t height, float scale) override {
        if (scale != scale_)
            drop_layers_ = true;
        width_ = width;
        height_ = height;
        scale_ = scale;
        // Sizing the element clears it, so that waits for the frame that
        // repaints it.
        resized_ = true;
    }

    void set_text_raster_policy(canvas::TextRasterPolicy policy) override {
        if (policy == text_raster_policy_)
            return;
        text_raster_policy_ = policy;
        // Retained layers hold text drawn under the old policy.
        drop_layers_ = true;
    }

    canvas::TextRasterPolicy text_raster_policy() const override { return text_raster_policy_; }

    bool read_current_rgba(std::vector<uint8_t>& pixels, uint32_t& pixel_w,
                           uint32_t& pixel_h) override {
        if (!frame_surface_ || !make_current() || !is_available())
            return false;
        canvas_.reset();
        if (!submit())
            return false;
        // The surface's size, which a resize() since that frame does not change.
        const int width = frame_surface_->width();
        const int height = frame_surface_->height();
        const auto info = SkImageInfo::Make(width, height, kRGBA_8888_SkColorType,
                                            kPremul_SkAlphaType, SkColorSpace::MakeSRGB());
        std::vector<uint8_t> read(info.computeMinByteSize());
        if (!frame_surface_->readPixels(SkPixmap(info, read.data(), info.minRowBytes()), 0, 0) ||
            !is_available())
            return false;
        pixels = std::move(read);
        pixel_w = static_cast<uint32_t>(width);
        pixel_h = static_cast<uint32_t>(height);
        return true;
    }

    bool is_available() const override { return usable() && context_ && !abandoned(); }

    skgpu::graphite::Context* graphite_context() const override { return nullptr; }
    double gpu_render_time_ms() const override { return 0.0; }
    bool gpu_render_timing_available() const override { return false; }

    void trim_gpu_resources(TrimLevel level) override {
        if (canvas_ || !make_current() || !is_available())
            return;
        context_->checkAsyncWorkCompletion();
        if (level.frees_everything())
            context_->freeGpuResources();
        else
            context_->performDeferredCleanup(level.idle());
    }

    // Ganesh does not report budgeted bytes, so this is the whole cache.
    GpuCacheBytes gpu_cache_bytes() const override {
        if (!is_available())
            return {};
        size_t bytes = 0;
        context_->getResourceCacheUsage(nullptr, &bytes);
        return {bytes, context_->getResourceCachePurgeableBytes()};
    }

    std::uint64_t idle_trim_count() const override { return idle_trim_.trims(); }

private:
    friend struct SkiaSurfaceWebTest;

    bool usable() const {
        return !lost_ && gl_context_ > 0 && !emscripten_is_webgl_context_lost(gl_context_);
    }

    bool make_current() const {
        return usable() &&
               emscripten_webgl_make_context_current(gl_context_) == EMSCRIPTEN_RESULT_SUCCESS;
    }

    // Skia can give up on its context while WebGL still works.
    bool abandoned() const { return abandon_reason_.has_value() || context_->abandoned(); }

    bool submit() {
        context_->flush();
        return is_available() && context_->submit();
    }

    void clear_context_resources() {
        canvas_.reset();
        retained_layers_.reset();
        frame_surface_.reset();
        canvas::ImageFileCache::instance().clear_backend(context_.get());
    }

    // For a context that must make no more GL calls.
    void drop_context() {
        if (!context_)
            return;
        context_->abandonContext();
        clear_context_resources();
        context_.reset();
    }

    bool rebuild_context() {
        if (context_)
            runtime::log_warn("SkiaSurface: rebuilding after Skia abandoned its context ({})",
                              abandon_reason_.value_or(-1));
        drop_context();
        abandon_reason_.reset();

        GrContextOptions options;
        options.fContextWillAbandonContext = this;
        options.fContextWillAbandonProc = [](void* self, GrContextAbandonReason reason) {
            // Skia is still using the context here, so only take note.
            static_cast<SkiaSurfaceWeb*>(self)->abandon_reason_ = static_cast<int>(reason);
        };
        context_ = GrDirectContexts::MakeGL(GrGLInterfaces::MakeWebGL(), options);
        if (!context_)
            return false;
        drop_layers_ = true;
        resized_ = true;
        return is_available();
    }

    void apply_pending_changes() {
        frame_surface_.reset();
        if (std::exchange(drop_layers_, false))
            retained_layers_ = canvas::SkiaCanvas::create_retained_layer_store();
        if (std::exchange(resized_, false))
            // In device pixels. The element's CSS size belongs to the page.
            emscripten_set_canvas_element_size(selector_.c_str(), pixel_width(), pixel_height());
    }

    // Returning true prevents the event's default action, without which the
    // browser never restores the context.
    static EM_BOOL on_lost(int, const void*, void* self) {
        auto& surface = *static_cast<SkiaSurfaceWeb*>(self);
        surface.lost_ = true;
        surface.drop_context();
        return EM_TRUE;
    }

    static EM_BOOL on_restored(int, const void*, void* self) {
        auto& surface = *static_cast<SkiaSurfaceWeb*>(self);
        surface.lost_ = false;
        if (surface.make_current())
            surface.rebuild_context();
        return EM_TRUE;
    }

    int pixel_width() const { return std::max(1, static_cast<int>(width_ * scale_)); }
    int pixel_height() const { return std::max(1, static_cast<int>(height_ * scale_)); }

    std::string selector_;
    uint32_t width_;
    uint32_t height_;
    float scale_;
    canvas::TextRasterPolicy text_raster_policy_;

    EMSCRIPTEN_WEBGL_CONTEXT_HANDLE gl_context_ = 0;
    bool lost_ = false; // between the browser's lost and restored events
    std::optional<int> abandon_reason_;
    sk_sp<GrDirectContext> context_;

    bool resized_ = true;
    bool drop_layers_ = true;
    bool frame_open_ = false;
    FrameOutcome last_outcome_ = FrameOutcome::recreate;
    GpuIdleTrimSchedule idle_trim_{GpuIdleTrimSchedule::Clock::now()};

    sk_sp<SkSurface> frame_surface_;
    std::shared_ptr<canvas::SkiaCanvas::RetainedLayerStore> retained_layers_;
    std::unique_ptr<canvas::SkiaCanvas> canvas_;
};

std::unique_ptr<SkiaSurface> SkiaSurface::create_webgl(const WebGlConfig& config) {
    auto surface = std::make_unique<SkiaSurfaceWeb>(
        config.canvas_selector ? config.canvas_selector : WebGlConfig{}.canvas_selector, config);
    if (!surface->init())
        return nullptr;
    return surface;
}

} // namespace vellum::render
