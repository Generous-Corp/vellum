#pragma once

// Objective-C class names are process-global. Use the same runtime identity
// suffix as the macOS view layer so different Vellum runtimes can share a host.
// Native mirror targets provide the identity suffix; keep standalone framework
// compiles defined with the unsuffixed name.
#ifndef VELLUM_VIEW_OBJC_SUFFIX
#define VELLUM_VIEW_OBJC_SUFFIX
#endif

#ifdef VELLUM_VIEW_OBJC_SUFFIX

#define VELLUM_RENDER_OBJC_PASTE2(a, b) a##b
#define VELLUM_RENDER_OBJC_PASTE(a, b) VELLUM_RENDER_OBJC_PASTE2(a, b)
#define VELLUM_RENDER_OBJC_NAME(base) VELLUM_RENDER_OBJC_PASTE(base, VELLUM_VIEW_OBJC_SUFFIX)

#define VellumMetalSurfaceView VELLUM_RENDER_OBJC_NAME(VellumMetalSurfaceView)

#endif  // VELLUM_VIEW_OBJC_SUFFIX
