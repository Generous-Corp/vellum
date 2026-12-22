#pragma once

// Per-binary-unique Objective-C class names for the macOS render layer, the
// render-side companion to core/view/platform/mac/vellum_mac_objc_names.h.
//
// metal_surface_mac.mm defines an ObjC class (VellumMetalSurfaceView, the
// CAMetalLayer-backed GPU surface view) compiled once into the shared vellum-render static
// library, so every plug-in linking vellum-render registers the SAME class name.
// Loading two Vellum plug-ins into one host then makes the objc runtime emit
// "Class X is implemented in both ..." and lets the first-loaded copy shadow the
// others — the same cross-plug-in collision the view layer fixes, here for the
// GPU surface view. (render_loop_apple.mm's display-link class is iOS-only —
// inside TARGET_OS_IPHONE — so it has no macOS copy to namespace.)
//
// The fix reuses the view layer's mechanism: each shipped binary compiles its
// own copy of these TUs with the per-binary token VELLUM_VIEW_OBJC_SUFFIX (set
// target-wide by _vellum_apply_view_mac_objc_suffix() in VellumUtils.cmake), so the
// class names become unique per binary and the shared vellum-render copies are not
// pulled in. The same token is shared so a single suffix identifies the binary
// across both the view and render clusters. No-op when the suffix is undefined.

#ifdef VELLUM_VIEW_OBJC_SUFFIX

#define VELLUM_RENDER_OBJC_PASTE2(a, b) a##b
#define VELLUM_RENDER_OBJC_PASTE(a, b) VELLUM_RENDER_OBJC_PASTE2(a, b)
#define VELLUM_RENDER_OBJC_NAME(base) VELLUM_RENDER_OBJC_PASTE(base, VELLUM_VIEW_OBJC_SUFFIX)

// GPU surface NSView (metal_surface_mac.mm). Its base name is distinct from
// the view layer's own `VellumMirrorMetalView` (window_host_mac.mm) so the two never
// share a name, suffixed or not, and both clusters can be compiled into one
// translation unit without one header's rename shadowing the other's.
#define VellumMetalSurfaceView VELLUM_RENDER_OBJC_NAME(VellumMetalSurfaceView)

#endif  // VELLUM_VIEW_OBJC_SUFFIX
