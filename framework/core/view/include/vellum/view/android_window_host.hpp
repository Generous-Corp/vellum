#pragma once

// Draws a View tree into an Android app's own surface.
//
// The app keeps its Activity and its SurfaceView. It calls install once from
// native start-up, creates a host with WindowHost::create(), and passes the
// surface on:
//
//   native start-up                  install_android_window_host()
//   surfaceChanged                   attach_android_surface()
//   surfaceDestroyed                 detach_android_surface()
//   onResume, onPause                WindowHost::show(), WindowHost::hide()
//   the view's onTouchEvent          dispatch_android_touch()
//
// Android may give the app its surface before there is a tree to draw. The app then
// keeps the surface and attaches it once the host exists.
//
// Call everything on the app's main thread. The host draws there too, from
// Choreographer callbacks, so nothing can use a surface after detach returns.
// Creating the first host also lets events::MainThreadDispatcher run work there.
//
// The host always draws with the GPU, whatever WindowOptions::use_gpu says. When
// the GPU is lost it starts it again up to three times, 300 ms apart, and then
// waits for show() or attach. Only a GPU that has shown 120 frames gets three new
// tries. WindowHost::gpu_surface() is a new object after a start, and null once the
// host has given up.
//
// Not supported yet: keys and text input, accessibility, a hovering mouse or
// pen, mouse wheels and buttons other than the first, and pen tilt.
//
// The tree is laid out over the whole surface. An app that draws behind the
// system bars reports their size with platform::Environment::publish().

#include <cstdint>
#include <string>

#if defined(__ANDROID__)
#include <jni.h>
#endif

struct ANativeWindow;

namespace vellum::view {

class WindowHost;

/// Registers Vellum's Dawn bootstrap and lets WindowHost::create() make Android
/// hosts. Repeat calls succeed and change nothing. A WindowHost factory that the
/// app set earlier is kept. On failure nothing is registered, `error` says why,
/// and the call can be repeated.
[[nodiscard]] bool install_android_window_host(std::string* error = nullptr);

/// The surface a host draws to. The size is in pixels; `density` is the display
/// density (DisplayMetrics.density) and converts it to the tree's units.
struct AndroidSurface final {
    ANativeWindow* window = nullptr;
    std::uint32_t width = 0;
    std::uint32_t height = 0;
    float density = 1.0f;
};

/// Gives `host` its surface, or its new size. The host keeps its own reference
/// to the window until detach. Another window replaces the current one.
/// Returns false, with the reason logged, when the host was not made by Vellum
/// on Android, the values are invalid, or the GPU could not use the window. The
/// host then has no surface, and a later attach can succeed. A call made while the
/// tree is being painted also returns false; it leaves the host as it was.
bool attach_android_surface(WindowHost& host, const AndroidSurface& surface);

/// Lets go of the window before returning, as surfaceDestroyed requires. The
/// tree keeps its state and is drawn in full on the next attach. A call made
/// while the tree is being painted drops that frame, and the GPU's own reference
/// to the window goes when the paint returns.
/// Touches still down are cancelled, as they are by WindowHost::hide().
void detach_android_surface(WindowHost& host);

#if defined(__ANDROID__)
/// Gives `host` a touch event of the view it draws in: a MotionEvent from that
/// view's onTouchEvent, whose coordinates are the view's own pixels. Return the
/// result from onTouchEvent. It is false only when the host has no surface or the
/// event could not be read. Handlers may destroy the host.
bool dispatch_android_touch(WindowHost& host, JNIEnv* env, jobject motion_event);
#endif

} // namespace vellum::view
