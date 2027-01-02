// The native half of HostActivity: a View tree drawn by the SDK's own window host.
#include "window_host.hpp"

#include <vellum/canvas/canvas.hpp>
#include <vellum/events/main_thread_dispatcher.hpp>
#include <vellum/view/android_window_host.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#include <android/log.h>
#include <android/native_window_jni.h>
#include <dawn/dawn_proc.h>
#include <dawn/native/DawnNative.h>

#include <chrono>
#include <memory>
#include <stdexcept>
#include <thread>
#include <utility>

#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "VellumTest", __VA_ARGS__)

namespace {

namespace vv = vellum::view;

struct State {
    vv::AndroidSurface surface;  // the app's own reference to the window
    std::unique_ptr<vv::View> root;
    std::unique_ptr<vv::WindowHost> host;
    bool resumed = false;
    bool drop_next_paint = false;
    bool throw_next_paint = false;
    bool close_in_layout = false;
    bool lose_in_frame = false;
    bool lose_after_frame = false;
    int lost_gpus = 0;
    int attached_in_paint = -1;
    int paints = 0;
    int paints_before_surface = 0;
};

State& state() {
    static State instance;
    return instance;
}

// The newest GPU, null once it is lost. The SDK does not offer the host's device, so this
// stands between it and Dawn.
WGPUDevice newest_gpu = nullptr;
WGPURequestDeviceCallbackInfo gpu_request;

WGPUFuture request_gpu(WGPUAdapter adapter, const WGPUDeviceDescriptor* descriptor,
                       WGPURequestDeviceCallbackInfo request) {
    gpu_request = request;
    request.callback = [](WGPURequestDeviceStatus status, WGPUDevice device, WGPUStringView message,
                          void* first, void* second) {
        newest_gpu = device;
        gpu_request.callback(status, device, message, first, second);
    };
    return dawn::native::GetProcs().adapterRequestDevice(adapter, descriptor, request);
}

void watch_for_gpus() {
    DawnProcTable procs = dawn::native::GetProcs();
    procs.adapterRequestDevice = request_gpu;
    dawnProcSetProcs(&procs);
}

// The GPU stops working, as after a driver reset. One that already did is not counted again.
void break_gpu() {
    auto* gpu = std::exchange(newest_gpu, nullptr);
    if (!gpu) return;
    dawn::native::GetProcs().deviceForceLoss(gpu, WGPUDeviceLostReason_Unknown, {"test", 4});
    ++state().lost_gpus;
}

// Four different corners, so a flip, a rotation or swapped channels all show.
class Quadrants final : public vv::View {
public:
    // Reports each touch in the tree's own units.
    void on_mouse_event(const vv::MouseEvent& event) override {
        vv::View::on_mouse_event(event);
        const char* phase = event.is_cancelled                          ? "cancel"
                            : event.phase == vv::MousePhase::press      ? "press"
                            : event.phase == vv::MousePhase::drag       ? "drag"
                            : event.phase == vv::MousePhase::release    ? "release"
                                                                        : "other";
        LOG("touch-%s id=%d x=%.1f y=%.1f finger=%d", phase, event.pointer_id, event.position.x,
            event.position.y, event.pointer_type == vv::PointerType::touch);
    }

    // An app may close its window from anywhere, layout included.
    void layout_children() override {
        vv::View::layout_children();
        if (std::exchange(state().close_in_layout, false)) state().host.reset();
    }

    void paint(vellum::canvas::Canvas& canvas) override {
        auto& s = state();
        ++s.paints;
        if (std::exchange(s.throw_next_paint, false)) {
            canvas.save();  // left open on purpose
            canvas.clip_rect(0, 0, 1, 1);
            throw std::runtime_error("test paint");
        }
        const float w = bounds().width / 2;
        const float h = bounds().height / 2;
        const auto fill = [&](float x, float y, std::uint32_t rgb) {
            canvas.set_fill_color(vellum::canvas::Color::hex(rgb));
            canvas.fill_rect(x, y, w, h);
        };
        fill(0, 0, 0xFF0000);
        fill(w, 0, 0x00FF00);
        fill(0, h, 0x0000FF);
        fill(w, h, 0xFFFF00);
        if (s.lose_in_frame) break_gpu();
        if (!s.drop_next_paint) return;
        // The surface goes away in the middle of a frame.
        s.drop_next_paint = false;
        vv::detach_android_surface(*s.host);
        s.attached_in_paint = vv::attach_android_surface(*s.host, s.surface);
    }
};

void start(JNIEnv*, jclass) {
    vv::View root;
    const bool early = vv::WindowHost::create(root, {}) != nullptr;
    const bool editor = vv::PluginViewHost::create(root, vv::PluginViewHost::Options{}) != nullptr;
    const bool first = vv::install_android_window_host();
    const bool second = vv::install_android_window_host();
    watch_for_gpus();
    LOG("host-install early=%d editor=%d first=%d second=%d", early, editor, first, second);
}

void surface(JNIEnv* env, jclass, jobject surface, jint width, jint height, jfloat density) {
    auto& s = state();
    ANativeWindow* window = ANativeWindow_fromSurface(env, surface);
    if (s.surface.window) ANativeWindow_release(s.surface.window);
    s.surface = {window, static_cast<std::uint32_t>(width), static_cast<std::uint32_t>(height),
                 density};
    s.paints_before_surface = s.paints;
    LOG("host-surface tree=%d attached=%d", s.host != nullptr,
        s.host && vv::attach_android_surface(*s.host, s.surface));
}

void surface_destroyed(JNIEnv*, jclass) {
    auto& s = state();
    if (s.host) vv::detach_android_surface(*s.host);
    if (s.surface.window) ANativeWindow_release(s.surface.window);
    s.surface = {};
    LOG("host-destroyed paints=%d", s.paints);
}

// Replaces the tree and its host, and hands the new host the surface it finds.
void tree(JNIEnv*, jclass) {
    auto& s = state();
    s.host.reset();
    s.root = std::make_unique<Quadrants>();
    s.host = vv::WindowHost::create(*s.root, {});
    if (!s.host) {
        LOG("error host");
        return;
    }
    if (s.resumed) s.host->show();
    LOG("host-tree surface-first=%d attached=%d", s.surface.window != nullptr,
        s.surface.window && vv::attach_android_surface(*s.host, s.surface));
}

void resume(JNIEnv*, jclass) {
    auto& s = state();
    LOG("host-resumed paints=%d", s.paints);
    s.resumed = true;
    if (s.host) s.host->show();
}

void pause(JNIEnv*, jclass) {
    auto& s = state();
    s.resumed = false;
    if (s.host) s.host->hide();
    LOG("host-paused paints=%d", s.paints);
}

void animate(JNIEnv*, jclass, jboolean on) {
    auto& host = state().host;
    if (on) host->set_idle_callback([] {
        if (state().lose_after_frame) break_gpu();
        state().host->mark_dirty();
    });
    else host->set_idle_callback({});
}

void drop_next_paint(JNIEnv*, jclass) {
    state().drop_next_paint = true;
    state().host->mark_dirty();
}

void reattach(JNIEnv*, jclass) {
    auto& s = state();
    LOG("host-dropped attached-in-paint=%d submitted=%d reattached=%d", s.attached_in_paint,
        s.host->last_frame_gpu_submission_observed(),
        vv::attach_android_surface(*s.host, s.surface));
}

void throw_next_paint(JNIEnv*, jclass) {
    state().throw_next_paint = true;
    state().host->mark_dirty();
}

// Closes a host from each call that lays the tree out.
void close_in_layout(JNIEnv* env, jclass type) {
    auto& s = state();
    s.close_in_layout = true;
    s.host->set_design_viewport(300, 300);
    const bool viewport = s.host != nullptr;
    tree(env, type);
    vv::detach_android_surface(*s.host);
    s.close_in_layout = true;
    const bool attached = vv::attach_android_surface(*s.host, s.surface);
    const bool attach = s.host != nullptr;
    tree(env, type);
    s.close_in_layout = true;
    const bool captured = !s.host->capture_back_buffer_png().empty();
    LOG("host-closed viewport=%d attach=%d attached=%d capture=%d captured=%d", viewport, attach,
        attached, s.host != nullptr, captured);
}

// Gives the host another surface, and then its own again.
void swap_surface(JNIEnv* env, jclass, jobject surface) {
    auto& s = state();
    ANativeWindow* window = ANativeWindow_fromSurface(env, surface);
    auto other = s.surface;
    other.window = window;
    const bool attached = vv::attach_android_surface(*s.host, other);
    LOG("host-swapped attached=%d back=%d", attached,
        vv::attach_android_surface(*s.host, s.surface));
    ANativeWindow_release(window);
}

void lose_gpu(JNIEnv*, jclass) {
    break_gpu();
    state().host->mark_dirty();
}

// Loses every GPU while a frame is drawn, or between frames once it has shown one, as
// after a drawing that hangs it. Returns how many were lost since the last call.
jint keep_losing_gpu(JNIEnv*, jclass, jboolean in_frame, jboolean after_frame) {
    auto& s = state();
    s.lose_in_frame = in_frame;
    s.lose_after_frame = after_frame;
    return std::exchange(s.lost_gpus, 0);
}

jboolean touch(JNIEnv* env, jclass, jobject event) {
    auto& host = state().host;
    return host && vv::dispatch_android_touch(*host, env, event);
}

// Letterboxes a square tree, so a touch lands right only if that is undone.
void design(JNIEnv*, jclass) {
    auto& s = state();
    s.host->set_design_viewport(300, 300);
    s.root->on_click = [] { LOG("touch-click count=1"); };
    LOG("touch-ready design=300");
}

// Work posted from another thread runs on the main thread, in order and on time.
void main_thread(JNIEnv*, jclass) {
    std::thread([] {
        using Dispatcher = vellum::events::MainThreadDispatcher;
        const auto start = std::chrono::steady_clock::now();
        const bool elsewhere = Dispatcher::is_main_thread();
        const bool posted = Dispatcher::call_async_after(
            [=] {
                const auto waited = std::chrono::steady_clock::now() - start;
                LOG("main-thread delayed=1 main=%d ms=%d", Dispatcher::is_main_thread(),
                    static_cast<int>(
                        std::chrono::duration_cast<std::chrono::milliseconds>(waited).count()));
            },
            300);
        int value = 0;
        const bool ran = Dispatcher::call_sync([&] { value = Dispatcher::is_main_thread() ? 1 : 2; });
        LOG("main-thread delayed=0 main=%d elsewhere=%d posted=%d ran=%d", value, elsewhere, posted,
            ran);
    }).detach();
}

jint paints(JNIEnv*, jclass) { return state().paints; }

jint paints_on_surface(JNIEnv*, jclass) { return state().paints - state().paints_before_surface; }

jbyteArray capture(JNIEnv* env, jclass) {
    const auto png = state().host->capture_back_buffer_png();
    const auto size = static_cast<jsize>(png.size());
    jbyteArray result = env->NewByteArray(size);
    if (result) env->SetByteArrayRegion(result, 0, size, reinterpret_cast<const jbyte*>(png.data()));
    return result;
}

}  // namespace

bool register_host_activity(JNIEnv* env) {
    jclass activity = env->FindClass("org/example/vellumtest/HostActivity");
    if (!activity) return false;
    const JNINativeMethod methods[] = {
        {"nativeStart", "()V", reinterpret_cast<void*>(start)},
        {"nativeSurface", "(Landroid/view/Surface;IIF)V", reinterpret_cast<void*>(surface)},
        {"nativeSurfaceDestroyed", "()V", reinterpret_cast<void*>(surface_destroyed)},
        {"nativeTree", "()V", reinterpret_cast<void*>(tree)},
        {"nativeResume", "()V", reinterpret_cast<void*>(resume)},
        {"nativePause", "()V", reinterpret_cast<void*>(pause)},
        {"nativeAnimate", "(Z)V", reinterpret_cast<void*>(animate)},
        {"nativeDropNextPaint", "()V", reinterpret_cast<void*>(drop_next_paint)},
        {"nativeReattach", "()V", reinterpret_cast<void*>(reattach)},
        {"nativeThrowNextPaint", "()V", reinterpret_cast<void*>(throw_next_paint)},
        {"nativeCloseInLayout", "()V", reinterpret_cast<void*>(close_in_layout)},
        {"nativeSwapSurface", "(Landroid/view/Surface;)V", reinterpret_cast<void*>(swap_surface)},
        {"nativeLoseGpu", "()V", reinterpret_cast<void*>(lose_gpu)},
        {"nativeKeepLosingGpu", "(ZZ)I", reinterpret_cast<void*>(keep_losing_gpu)},
        {"nativeTouch", "(Landroid/view/MotionEvent;)Z", reinterpret_cast<void*>(touch)},
        {"nativeDesign", "()V", reinterpret_cast<void*>(design)},
        {"nativeMainThread", "()V", reinterpret_cast<void*>(main_thread)},
        {"nativePaints", "()I", reinterpret_cast<void*>(paints)},
        {"nativePaintsOnSurface", "()I", reinterpret_cast<void*>(paints_on_surface)},
        {"nativeCapture", "()[B", reinterpret_cast<void*>(capture)},
    };
    return env->RegisterNatives(activity, methods, sizeof(methods) / sizeof(methods[0])) == JNI_OK;
}
