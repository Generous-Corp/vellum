#pragma once

#include <cstddef>
#include <string>

class SkCanvas;

namespace vellum::graphics {

struct Scene;
struct SkiaRasterOptions;

namespace detail {

// Bounds allocations owned by the capture, including nested effect surfaces.
inline constexpr std::size_t kRasterByteBudget = 256U * 1024U * 1024U;

bool paint_skia_raster_scene(SkCanvas& canvas, const Scene& scene,
                             const SkiaRasterOptions& options, std::string* error);

}  // namespace detail
}  // namespace vellum::graphics
