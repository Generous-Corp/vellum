#pragma once

#include <cstdint>

namespace gpu_runtime {

class GpuSurface;

namespace detail {

// Render-thread access to signals published by Dawn callbacks. These functions
// are supplied by the Dawn device implementation on supported renderer pins.
bool take_dawn_surface_oom(GpuSurface& surface);
// Validation and internal errors the surface's device has reported.
std::uint64_t dawn_surface_rejected(const GpuSurface& surface);
bool dawn_surface_device_lost(const GpuSurface& surface);
void discard_dawn_surface_frame(GpuSurface& surface);
bool recreate_dawn_surface_device(GpuSurface& surface);
bool present_dawn_surface_frame(GpuSurface& surface, bool ready);

// A renderer compiled with a legacy or test surface can still use Graphite's
// signals. The Dawn recovery functions only apply to the device runtime surface.
template<class Surface> bool take_dawn_surface_oom(Surface&) { return false; }
// The framework's own surface counts its errors in rejected_gpu_work().
template<class Surface> std::uint64_t dawn_surface_rejected(const Surface& surface) {
    return rejected_gpu_work(surface);
}
template<class Surface> bool dawn_surface_device_lost(const Surface&) { return false; }
template<class Surface> void discard_dawn_surface_frame(Surface& surface) {
    if constexpr (requires { surface.discard_frame(); }) surface.discard_frame();
}
template<class Surface> bool recreate_dawn_surface_device(Surface&) { return false; }
template<class Surface> bool present_dawn_surface_frame(Surface& surface, bool ready) {
    if (ready) surface.end_frame();
    else discard_dawn_surface_frame(surface);
    return ready;
}

} // namespace detail
} // namespace gpu_runtime
