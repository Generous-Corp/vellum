#include <vellum/graphics/scene_acceptance.hpp>
#include <vellum/graphics/skia_raster_surface.hpp>

#include "skia_raster_paint.hpp"

#include "include/core/SkCanvas.h"
#include "include/core/SkColorSpace.h"
#include "include/core/SkData.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkPixmap.h"
#include "include/core/SkSurface.h"
#include "include/core/SkSurfaceProps.h"
#include "include/encode/SkPngEncoder.h"

#include <cmath>
#include <fstream>
#include <limits>
#include <new>
#include <utility>

namespace vellum::graphics {
namespace {

void set_error(std::string* error, const char* message) {
    if (error) *error = message;
}

SkImageInfo raster_info(int width, int height) {
    return SkImageInfo::Make(width, height, kRGBA_8888_SkColorType, kPremul_SkAlphaType,
                             SkColorSpace::MakeSRGB());
}

}  // namespace

SkiaRasterFrame render_skia_raster_rgba(const Scene& scene, const SkiaRasterOptions& options,
                                       std::string* error) {
    if (error) error->clear();
    const float width = scene.width * options.scale;
    const float height = scene.height * options.scale;
    constexpr double max_dimension = std::numeric_limits<int>::max();
    if (!std::isfinite(width) || !std::isfinite(height) || width < 1 || height < 1 ||
        width > max_dimension || height > max_dimension || options.scale <= 0 ||
        scene.width <= 0 || scene.height <= 0) {
        set_error(error, "Invalid Skia raster dimensions or scale");
        return {};
    }
    try {
        const auto info = raster_info(static_cast<int>(width), static_cast<int>(height));
        const auto byte_count = info.computeMinByteSize();
        if (byte_count > detail::kRasterByteBudget / 2U) {
            set_error(error, "Skia raster capture exceeds the pixel budget");
            return {};
        }

        const auto acceptance = accept_scene(scene);
        if (!acceptance.accepted) {
            if (error) *error = acceptance.reason;
            return {};
        }
        const auto props = options.chromium_text_raster
            ? SkSurfaceProps(0, kUnknown_SkPixelGeometry, 0.0F, 1.0F)
            : SkSurfaceProps();
        auto surface = SkSurfaces::Raster(info, &props);
        if (!surface) {
            set_error(error, "Could not allocate the Skia raster surface");
            return {};
        }
        if (!detail::paint_skia_raster_scene(*surface->getCanvas(), scene, options, error)) {
            return {};
        }

        std::vector<std::uint8_t> pixels(byte_count);
        const SkPixmap pixmap(info, pixels.data(), info.minRowBytes());
        if (!surface->readPixels(pixmap, 0, 0)) {
            set_error(error, "Could not read the Skia raster pixels");
            return {};
        }
        return {static_cast<std::uint32_t>(info.width()),
                static_cast<std::uint32_t>(info.height()), std::move(pixels)};
    } catch (const std::bad_alloc&) {
        set_error(error, "Could not allocate the Skia raster capture");
        return {};
    }
}

std::vector<std::uint8_t> render_skia_raster_png(
    const Scene& scene, const SkiaRasterOptions& options, std::string* error) {
    const auto frame = render_skia_raster_rgba(scene, options, error);
    if (frame.pixels.empty()) return {};

    try {
        const auto info = raster_info(static_cast<int>(frame.width), static_cast<int>(frame.height));
        const SkPixmap pixmap(info, frame.pixels.data(), info.minRowBytes());
        const auto png = SkPngEncoder::Encode(pixmap, SkPngEncoder::Options{});
        if (!png || png->isEmpty()) {
            set_error(error, "Could not encode the Skia raster PNG");
            return {};
        }
        const auto* bytes = static_cast<const std::uint8_t*>(png->data());
        return {bytes, bytes + png->size()};
    } catch (const std::bad_alloc&) {
        set_error(error, "Could not allocate the Skia raster PNG");
        return {};
    }
}

bool write_skia_raster_png(const Scene& scene, const std::filesystem::path& path,
                           const SkiaRasterOptions& options, std::string* error) {
    const auto png = render_skia_raster_png(scene, options, error);
    if (png.empty()) return false;
    std::ofstream output(path, std::ios::binary);
    if (!output) {
        set_error(error, "Could not open the Skia raster PNG destination");
        return false;
    }
    output.write(reinterpret_cast<const char*>(png.data()), static_cast<std::streamsize>(png.size()));
    output.close();
    if (output.fail()) {
        set_error(error, "Could not write the Skia raster PNG");
        return false;
    }
    return true;
}

}  // namespace vellum::graphics
