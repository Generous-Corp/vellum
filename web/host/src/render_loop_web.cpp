// RenderLoop for the browser, paced by requestAnimationFrame.
//
// One animation frame is requested per request_frame() burst, and none while
// nothing has asked for a frame, so an idle page runs no callbacks. The browser
// calls back on the main thread, where rendering must happen.
//
// A requested animation frame outlives this object: it cannot be cancelled
// without keeping its id in step with stop() and start(). Each one therefore
// holds its own reference to the shared core and never touches the loop.

#include <vellum/render/render_loop.hpp>

#include "render_loop_state.hpp"

#include <emscripten/html5.h>

#include <memory>
#include <utility>

namespace vellum::render {

namespace {

struct FrameCore {
    RenderLoopState state;
    FrameCallback callback;
    bool scheduled = false;
};

void schedule(const std::shared_ptr<FrameCore>& core);

EM_BOOL on_animation_frame(double, void* context) {
    std::unique_ptr<std::shared_ptr<FrameCore>> held(
        static_cast<std::shared_ptr<FrameCore>*>(context));
    const std::shared_ptr<FrameCore> core = *held;
    // Cleared first: a request made by the callback needs a frame of its own.
    core->scheduled = false;
    if (core->state.consume_frame_request() && core->callback) {
        // The callback may stop or restart the loop, which replaces it.
        const FrameCallback callback = core->callback;
        callback();
    }
    return EM_FALSE;
}

void schedule(const std::shared_ptr<FrameCore>& core) {
    if (core->scheduled || !core->state.is_running())
        return;
    core->scheduled = true;
    emscripten_request_animation_frame(&on_animation_frame, new std::shared_ptr<FrameCore>(core));
}

class WebRenderLoop final : public RenderLoop {
public:
    ~WebRenderLoop() override {
        stop();
        // A pending animation frame keeps the core; it need not keep what the callback captured.
        core_->callback = nullptr;
    }

    void start(FrameCallback on_frame) override {
        // A repeated start keeps the active callback, as on other platforms.
        if (core_->state.start())
            core_->callback = std::move(on_frame);
        schedule(core_);
    }

    void stop() override { core_->state.stop(); }

    void request_frame() override {
        core_->state.request_frame();
        schedule(core_);
    }

    bool is_running() const override { return core_->state.is_running(); }

    RenderLoopBackend backend() const override { return RenderLoopBackend::raf; }

private:
    std::shared_ptr<FrameCore> core_ = std::make_shared<FrameCore>();
};

} // namespace

std::unique_ptr<RenderLoop> RenderLoop::create(void*) { return std::make_unique<WebRenderLoop>(); }

// A page has no thread for a timer loop to run on.
std::unique_ptr<RenderLoop> RenderLoop::create_timer_loop() { return create(); }

} // namespace vellum::render
