// WindowHost for a <canvas>. Input is in input_web.cpp, drawing in
// skia_surface_web.cpp and pacing in render_loop_web.cpp; the frame follows the
// same steps as the native hosts (host_frame_pump.hpp).

#include <vellum/web/browser_window_host.hpp>

#include "input_web.hpp"

#include <vellum/canvas/canvas.hpp>
#include <vellum/events/main_thread_dispatcher.hpp>
#include <vellum/render/render_loop.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/window_host.hpp>

#include <emscripten/em_js.h>
#include <emscripten/emscripten.h>
#include <emscripten/eventloop.h>

#include "include/core/SkData.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkPixmap.h"
#include "include/encode/SkPngEncoder.h"

#include <algorithm>
#include <cmath>
#include <deque>
#include <memory>
#include <utility>
#include <vector>

// clang-format off
// Two windows in one canvas would both draw and listen there. The canvas itself
// says who has it, since different selectors can find the same one. The claim
// holds the element, which the page may take out before the window is gone, and
// what the page had on it. The owner also hears when the browser gives a lost
// context back: what it had drawn is gone, and an idle window would stay blank.
// Everything else finds the element by `name`: the page may put another one
// where the selector finds it.
EM_JS(bool, vellum_canvas_claim, (const char* selector, const char* name, vellum::view::WindowHost* owner), {
    var canvas = document.querySelector(UTF8ToString(selector));
    if (!canvas || canvas.vellumWindow) return false;
    var stop = new AbortController();
    var claim = { canvas, stop, styles: Module["vellumStyles"](canvas), buffer: new Map() };
    for (var size of ["width", "height"]) claim.buffer.set(size, canvas.getAttribute(size));
    specialHTMLTargets[claim.name = UTF8ToString(name)] = canvas;
    var claims = Module["vellumWindows"] || (Module["vellumWindows"] = new Map());
    claims.set(owner, claim);
    canvas.vellumWindow = owner;
    canvas.addEventListener("webglcontextrestored", () => _vellum_window_restored(owner),
                            { signal: stop.signal });
    return true;
});

// The page gets its canvas back with its own size and styles, except for a style
// it has changed since, and empty if a window drew there.
EM_JS(void, vellum_canvas_release, (vellum::view::WindowHost* owner, bool drawn), {
    var claims = Module["vellumWindows"];
    var claim = claims && claims.get(owner);
    if (!claim) return;
    claims.delete(owner);
    delete specialHTMLTargets[claim.name];
    claim.stop.abort();
    var canvas = claim.canvas;
    delete canvas.vellumWindow;
    claim.styles.restoreAll();
    if (drawn) canvas.width = 0;  // Setting the size it has does not empty it.
    for (var [name, had] of claim.buffer) {
        if (canvas.getAttribute(name) === had) continue;
        if (had === null) canvas.removeAttribute(name);
        else canvas.setAttribute(name, had);
    }
});

// Where CSS leaves its size open, a canvas is as large as its pixel buffer, which
// the surface sets to device pixels: the canvas would grow with every frame. One
// that has only its proportions from the buffer keeps those and still follows
// the page. Changing the buffer empties it.
EM_JS(void, vellum_canvas_hold_size, (vellum::view::WindowHost* owner), {
    var claim = Module["vellumWindows"].get(owner);
    var canvas = claim.canvas;
    var size = () => { var s = getComputedStyle(canvas); return [s.width, s.height]; };
    var before = size();
    var pixels = [canvas.width, canvas.height];
    var with_buffer = (width, height) => {
        [canvas.width, canvas.height] = [width, height];
        var seen = size();
        [canvas.width, canvas.height] = pixels;
        return seen;
    };
    var larger = with_buffer(pixels[0] * 2, pixels[1] * 2);
    if (larger[0] !== before[0]) claim.styles.set("width", before[0]);
    if (larger[1] !== before[1]) claim.styles.set("height", before[1]);
    var wider = with_buffer(pixels[0] * 2, pixels[1]);
    if (wider[0] !== before[0] || wider[1] !== before[1])
        claim.styles.set("aspect-ratio", pixels[0] + " / " + pixels[1]);
});

EM_JS(void, vellum_canvas_show, (vellum::view::WindowHost* owner, bool visible), {
    var claim = Module["vellumWindows"].get(owner);
    if (visible) claim.styles.restore("display");
    else claim.styles.set("display", "none", "important");
});

EM_JS(bool, vellum_canvas_lost, (vellum::view::WindowHost* owner), {
    return Module["vellumWindows"].get(owner).canvas.getContext("webgl2").isContextLost();
});

EM_JS_DEPS(vellum_window, "$UTF8ToString,$specialHTMLTargets");
// clang-format on

extern "C" EMSCRIPTEN_KEEPALIVE void vellum_window_restored(vellum::view::WindowHost* host) {
    host->repaint();
}

namespace vellum::view::web {
namespace {

/// Work posted to the main thread. It runs from a browser task of its own, not
/// from a frame, so it also runs while the page is in the background.
class TaskQueue : public std::enable_shared_from_this<TaskQueue> {
public:
    ~TaskQueue() { cancel(); }

    bool post(events::Task task, int delay_ms) {
        if (!task || closed_)
            return false;
        entries_.push_back(std::make_unique<Entry>(Entry{this, std::move(task)}));
        Entry* entry = entries_.back().get();
        entry->timer = emscripten_set_timeout(
            [](void* raw) {
                auto* due = static_cast<Entry*>(raw);
                due->queue->run(due);
            },
            std::max(0, delay_ms), entry);
        return true;
    }

    /// Takes no more work, and runs what was accepted, because whoever posted it
    /// may be waiting for it. Once a task has destroyed the host, the rest is
    /// dropped: it may be about what went with the host.
    void close(const bool& host_alive) {
        const auto self = shared_from_this();
        closed_ = true;
        while (host_alive && !entries_.empty())
            run(entries_.front().get());
        cancel();
    }

    /// Takes no more work, and drops what was accepted.
    void cancel() {
        closed_ = true;
        const auto dropped = std::exchange(entries_, {});
        for (const auto& entry : dropped)
            emscripten_clear_timeout(entry->timer);
    }

private:
    struct Entry {
        TaskQueue* queue;
        events::Task task;
        int timer = 0; ///< Cancelled before the entry goes.
    };

    void run(Entry* due) {
        const auto self = shared_from_this();
        const auto it = std::find_if(entries_.begin(), entries_.end(),
                                     [due](const auto& entry) { return entry.get() == due; });
        const std::unique_ptr<Entry> entry = std::move(*it);
        entries_.erase(it);
        emscripten_clear_timeout(entry->timer);
        entry->task();
    }

    std::deque<std::unique_ptr<Entry>> entries_;
    bool closed_ = false;
};

class BrowserWindowHost final : public WindowHost {
public:
    BrowserWindowHost(View& root, const WindowOptions& options, std::string selector)
        : root_(root), background_(options.background_rgb), selector_(std::move(selector)),
          router_(root, [this] { repaint(); }) {}

    ~BrowserWindowHost() override {
        *alive_ = false;
        closing_ = true; // For a view that asks for it while the window goes.
        loop_->stop();
        if (const auto tasks = stop_dispatcher())
            tasks->cancel();
        // Before the router and the tree they report to.
        input_.reset();
        // The tree may outlive its window. A window that was refused never had it.
        if (surface_) {
            root_.set_frame_clock(nullptr);
            root_.set_window_host(nullptr);
        }
        vellum_canvas_release(this, surface_ != nullptr);
    }

    bool init() {
        install_style_claims();
        static int windows = 0;
        const std::string name = "vellum-window-" + std::to_string(++windows);
        if (!vellum_canvas_claim(selector_.c_str(), name.c_str(), this)) {
            runtime::log_error("WindowHost: '{}' finds no canvas, or one that has a window", selector_);
            return false;
        }
        const std::string selector = std::exchange(selector_, name);
        box_ = measure_canvas(selector_);
        displayed_ = has_box();
        render::SkiaSurface::WebGlConfig config;
        config.canvas_selector = selector_.c_str();
        config.width = static_cast<uint32_t>(std::lround(box_.width));
        config.height = static_cast<uint32_t>(std::lround(box_.height));
        config.scale_factor = box_.device_pixel_ratio;
        surface_ = render::SkiaSurface::create_webgl(config);
        if (!surface_) {
            runtime::log_error("WindowHost: no window in the canvas '{}'", selector);
            return false;
        }
        // Not before: a canvas that cannot take a window keeps what it shows.
        vellum_canvas_hold_size(this);
        root_.set_frame_clock(&clock_);
        input_ = std::make_unique<WebInputListeners>(
            selector_, root_, router_, [this] { return placement(); },
            [this](CanvasBox box) { resized(box); });
        return lay_out();
    }

    void show() override {
        visible_ = true;
        vellum_canvas_show(this, true);
        repaint();
    }
    void hide() override {
        visible_ = false;
        vellum_canvas_show(this, false);
        input_->leave(); // Last: a view that loses the focus may destroy this host.
    }
    bool is_visible() const override { return visible_; }

    void repaint() override {
        needs_repaint_ = true;
        request_frame();
    }

    void run_event_loop() override {
        if (loop_->is_running())
            return;
        start_dispatcher();
        loop_->start([this] { frame(); });
        show();
    }
    bool event_loop_blocks_until_close() const override { return false; }

    void request_close() override {
        // A task that closing runs may ask to close as well, and so may the callback.
        if (std::exchange(closing_, true))
            return;
        const auto alive = alive_;
        // Runs on every way out.
        const std::shared_ptr<void> closing(nullptr, [this, alive](void*) {
            if (*alive)
                closing_ = false;
        });
        router_.blur();
        if (!*alive)
            return;
        loop_->stop();
        // One of the tasks still posted may destroy this host.
        if (const auto tasks = stop_dispatcher())
            tasks->close(*alive);
        if (!*alive)
            return;
        hide();
        if (!*alive)
            return;
        // The callback usually destroys this host, and itself with it.
        if (const auto closed = close_callback_)
            closed();
    }

    void set_close_callback(std::function<void()> callback) override {
        close_callback_ = std::move(callback);
    }
    void set_idle_callback(std::function<void()> callback) override {
        idle_callback_ = std::move(callback);
        request_frame();
    }
    void set_resize_callback(ResizeCallback callback) override {
        resize_callback_ = std::move(callback);
    }

    ContentSize get_content_size() const override {
        return {static_cast<uint32_t>(std::lround(box_.width)),
                static_cast<uint32_t>(std::lround(box_.height))};
    }
    float dpi_scale() const override { return box_.device_pixel_ratio; }
    /// False while the browser has taken the WebGL context away.
    bool is_gpu_backed() const override { return surface_ && surface_->is_available(); }
    void invalidate_input_state() override { router_.blur(); }

    void set_design_viewport(float width, float height) override {
        design_width_ = std::max(0.0f, width);
        design_height_ = std::max(0.0f, height);
        if (lay_out())
            repaint();
    }
    bool design_viewport_transform(float& sx, float& sy, float& tx, float& ty) const override {
        return compute_design_viewport_transform(box_.width, box_.height, design_width_,
                                                 design_height_, sx, sy, tx, ty);
    }

    std::vector<uint8_t> capture_png() override { return capture_back_buffer_png(); }
    std::vector<uint8_t> capture_back_buffer_png() override {
        std::vector<uint8_t> pixels;
        uint32_t width = 0, height = 0;
        // Not painted, or the window was destroyed by a view that painted.
        if (!paint() || !surface_->read_current_rgba(pixels, width, height))
            return {};
        const auto info = SkImageInfo::Make(static_cast<int>(width), static_cast<int>(height),
                                            kRGBA_8888_SkColorType, kUnpremul_SkAlphaType);
        const auto png = SkPngEncoder::Encode({info, pixels.data(), info.minRowBytes()}, {});
        if (!png)
            return {};
        return {png->bytes(), png->bytes() + png->size()};
    }
    bool supports_back_buffer_capture() const override { return true; }

private:
    RootPlacement placement() const {
        float sx = 1, sy = 1, tx = 0, ty = 0;
        design_viewport_transform(sx, sy, tx, ty);
        return {sx, tx, ty};
    }

    bool has_box() const { return box_.width > 0 && box_.height > 0; }

    /// False when a view's resize or layout callback destroyed this host.
    [[nodiscard]] bool lay_out() {
        const auto alive = alive_;
        View& root = root_;
        const bool fixed = design_width_ > 0 && design_height_ > 0;
        root.set_bounds({0, 0, fixed ? design_width_ : box_.width,
                         fixed ? design_height_ : box_.height});
        if (*alive)
            root.layout_children();
        return *alive;
    }

    void resized(CanvasBox box) {
        const bool was_displayed = std::exchange(displayed_, box.width > 0 && box.height > 0);
        // Nothing to lay out for while the canvas is not displayed, or to type into.
        if (!displayed_) {
            if (was_displayed)
                input_->leave();
            return;
        }
        const bool same_size = box.width == box_.width && box.height == box_.height;
        if (same_size && box.device_pixel_ratio == box_.device_pixel_ratio) {
            if (!was_displayed)
                repaint();
            return;
        }
        // It had no size to hold when the window opened.
        if (!has_box())
            vellum_canvas_hold_size(this);
        box_ = box;
        surface_->resize(static_cast<uint32_t>(std::lround(box.width)),
                         static_cast<uint32_t>(std::lround(box.height)), box.device_pixel_ratio);
        // Now, so that input before the next frame meets the new layout.
        const auto alive = alive_;
        if (!lay_out())
            return;
        if (!same_size && resize_callback_) {
            const auto size = get_content_size();
            const auto callback = resize_callback_;
            callback(size.width, size.height);
        }
        if (*alive)
            repaint();
    }

    /// None while nobody sees the canvas or its context is lost. show(), resized()
    /// and vellum_window_restored() ask again.
    void request_frame() {
        if (visible_ && displayed_ && !vellum_canvas_lost(this))
            loop_->request_frame();
    }

    void frame() {
        const auto alive = alive_;
        // The page may have hidden the canvas in a way that has no event.
        input_->measure();
        if (!*alive)
            return;
        if (!visible_ || !displayed_) {
            pump_.note_frame_skipped();
            return;
        }
        const bool repaint_owed = settle_stationary_hover_for_frame(root_, needs_repaint_);
        if (!*alive)
            return;
        needs_repaint_ = repaint_owed;
        input_->sync();
        if (!*alive)
            return;
        if (const auto idle = idle_callback_) {
            idle();
            if (!*alive)
                return;
        }

        if (retry_.take_due(render::FrameRetry::Clock::now()))
            needs_repaint_ = true;
        const auto tick = begin_host_frame(&root_, clock_, pump_, emscripten_get_now() / 1000.0,
                                           needs_repaint_);
        if (!*alive)
            return;
        if (tick.should_render) {
            advance_host_frame(&root_, clock_, tick.dt);
            if (!*alive)
                return;
            if (host_frame_composites(tick, needs_repaint_))
                paint();
            if (!*alive)
                return;
        }

        if (needs_repaint_ || tick.continuous || idle_callback_ || retry_.pending())
            request_frame();
        else
            pump_.note_frame_skipped();
    }

    /// Ends a paint on every way out, unless the host is gone. After an error the
    /// repaint stays owed, for the next frame anything asks for.
    struct Painting {
        explicit Painting(BrowserWindowHost& host) : host_(host), alive_(host.alive_) {
            host_.painting_ = true;
            host_.needs_repaint_ = false;
        }
        ~Painting() {
            if (!*alive_)
                return;
            host_.painting_ = false;
            if (!finished)
                host_.needs_repaint_ = true;
        }
        Painting(const Painting&) = delete;
        Painting& operator=(const Painting&) = delete;
        bool alive() const { return *alive_; }
        bool finished = false;

    private:
        BrowserWindowHost& host_;
        const std::shared_ptr<bool> alive_;
    };

    /// Whether a frame was painted and this host is still there.
    bool paint() {
        if (painting_)
            return false;
        if (!has_box()) {
            // resized() asks again once there is one.
            needs_repaint_ = false;
            return false;
        }
        // A view that paints may destroy this host. The surface then stays until
        // its canvas is no longer in use.
        const auto surface = surface_;
        View& root = root_;
        auto* canvas = surface->begin_frame();
        if (!canvas) {
            // The repaint stays owed, and every frame tries again.
            needs_repaint_ = true;
            return false;
        }
        // A view may ask for a repaint while it paints. That one is for the next
        // frame, so the request this frame answers is cleared first.
        Painting painting(*this);
        if (!lay_out())
            return false;
        canvas->set_fill_color(canvas::Color::rgba8((background_ >> 16) & 0xFF,
                                                    (background_ >> 8) & 0xFF,
                                                    background_ & 0xFF));
        // The buffer's size: the box may end within the last pixel.
        const auto size = get_content_size();
        canvas->fill_rect(0, 0, static_cast<float>(size.width), static_cast<float>(size.height));
        const auto at = placement();
        const int saved = canvas->save_count();
        canvas->save();
        canvas->translate(at.left, at.top);
        canvas->scale(at.scale, at.scale);
        paint_root(*canvas, root);
        if (!painting.alive())
            return false;
        // In root coordinates, like the input that reaches them.
        View::paint_overlays(*canvas, &root);
        if (!painting.alive())
            return false;
        canvas->restore_to_count(saved);
        const auto outcome = surface->end_frame();
        painting.finished = true;
        retry_.finish(outcome, render::FrameRetry::Clock::now());
        return render::frame_reached_output(outcome);
    }

    void start_dispatcher() {
        tasks_ = std::make_shared<TaskQueue>();
        const auto post = [tasks = tasks_](events::Task task, int delay_ms) {
            return tasks->post(std::move(task), delay_ms);
        };
        // The build has one thread.
        dispatcher_ = events::MainThreadDispatcher::register_backend(
            {[post](events::Task task) { return post(std::move(task), 0); }, [] { return true; },
             post});
    }
    /// The queue, for its caller to close or cancel, or null.
    std::shared_ptr<TaskQueue> stop_dispatcher() {
        if (tasks_)
            events::MainThreadDispatcher::unregister_backend(dispatcher_);
        return std::exchange(tasks_, nullptr);
    }

    View& root_;
    const std::uint32_t background_;
    std::string selector_;
    CanvasBox box_;
    float design_width_ = 0;
    float design_height_ = 0;
    bool visible_ = false;   ///< Shown by the program.
    bool displayed_ = false; ///< Given a box by the page, and visible.
    bool needs_repaint_ = true;
    bool painting_ = false;
    bool closing_ = false;

    std::unique_ptr<render::RenderLoop> loop_ = render::RenderLoop::create();
    std::shared_ptr<render::SkiaSurface> surface_;
    render::FrameRetry retry_;
    FrameClock clock_;
    HostFramePump pump_;
    WebInputRouter router_;
    std::unique_ptr<WebInputListeners> input_;

    std::function<void()> close_callback_;
    std::function<void()> idle_callback_;
    ResizeCallback resize_callback_;
    std::shared_ptr<TaskQueue> tasks_;
    events::MainThreadDispatcher::Token dispatcher_ = 0;
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
};

} // namespace
} // namespace vellum::view::web

namespace vellum::web {

void install_browser_window_host(std::string canvas_selector) {
    using namespace view;
    WindowHost::set_factory(
        [selector = std::move(canvas_selector)](
            View& root, const WindowOptions& options) -> std::unique_ptr<WindowHost> {
            auto host = std::make_unique<view::web::BrowserWindowHost>(root, options, selector);
            return host->init() ? std::move(host) : nullptr;
        });
}

} // namespace vellum::web
