// The native half of HostActivity: a View tree drawn by the SDK's own window host.
#include "window_host.hpp"

#include <vellum/canvas/canvas.hpp>
#include <vellum/view/android_window_host.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/window_host.hpp>

#include <android/log.h>
#include <android/native_window_jni.h>

#include <memory>

#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "VellumTest", __VA_ARGS__)

namespace {

namespace vv = vellum::view;

struct State {
    vv::AndroidSurface surface;  // the app's own reference to the window
    std::unique_ptr<vv::View> root;
    std::unique_ptr<vv::WindowHost> host;
    bool resumed = false;
    bool drop_next_paint = false;
    int attached_in_paint = -1;
    int paints = 0;
};

State& state() {
    static State instance;
    return instance;
}

// Four different corners, so a flip, a rotation or swapped channels all show.
class Quadrants final : public vv::View {
public:
    void paint(vellum::canvas::Canvas& canvas) override {
        auto& s = state();
        ++s.paints;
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
    LOG("host-install early=%d editor=%d first=%d second=%d", early, editor, first, second);
}

void surface(JNIEnv* env, jclass, jobject surface, jint width, jint height, jfloat density) {
    auto& s = state();
    ANativeWindow* window = ANativeWindow_fromSurface(env, surface);
    if (s.surface.window) ANativeWindow_release(s.surface.window);
    s.surface = {window, static_cast<std::uint32_t>(width), static_cast<std::uint32_t>(height),
                 density};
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
    if (on) host->set_idle_callback([] { state().host->mark_dirty(); });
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

jint paints(JNIEnv*, jclass) { return state().paints; }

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
        {"nativePaints", "()I", reinterpret_cast<void*>(paints)},
        {"nativeCapture", "()[B", reinterpret_cast<void*>(capture)},
    };
    return env->RegisterNatives(activity, methods, sizeof(methods) / sizeof(methods[0])) == JNI_OK;
}
