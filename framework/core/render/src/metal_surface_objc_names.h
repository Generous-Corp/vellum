#pragma once

// Objective-C class names are process-global. Use the same runtime identity
// suffix as the macOS view layer so different Vellum runtimes can share a host.
// The mirror build sets the suffix; a standalone framework build gets none.
#ifndef VELLUM_VIEW_OBJC_SUFFIX
#define VELLUM_VIEW_OBJC_SUFFIX
#endif

#define VELLUM_RENDER_OBJC_PASTE2(a, b) a##b
#define VELLUM_RENDER_OBJC_PASTE(a, b) VELLUM_RENDER_OBJC_PASTE2(a, b)
#define VELLUM_RENDER_OBJC_NAME(base) VELLUM_RENDER_OBJC_PASTE(base, VELLUM_VIEW_OBJC_SUFFIX)

#define VellumMetalSurfaceView VELLUM_RENDER_OBJC_NAME(VellumMetalSurfaceView)
