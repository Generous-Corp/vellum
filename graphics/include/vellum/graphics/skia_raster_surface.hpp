#pragma once

#include <cstdint>
#include <filesystem>
#include <string>
#include <string_view>
#include <vector>

#include <vellum/graphics/lowering_diagnostic.hpp>

namespace vellum::graphics {

struct Scene;

struct SkiaRasterOptions final {
    float scale = 1.0F;
    std::string font_directory;
    bool chromium_text_raster = false;
};

struct SkiaRasterFrame final {
    std::uint32_t width = 0;
    std::uint32_t height = 0;
    /// Tightly packed, premultiplied sRGB RGBA8 in top-to-bottom row order.
    std::vector<std::uint8_t> pixels;
};

/// Renders an evaluated scene on the CPU using the Skia SDK provider.
/// Scaled dimensions truncate to whole pixels. An invalid scene or a failed
/// capture returns an empty frame or PNG and can report the reason in error.
[[nodiscard]] SkiaRasterFrame render_skia_raster_rgba(
    const Scene& scene, const SkiaRasterOptions& options = {}, std::string* error = nullptr);

[[nodiscard]] std::vector<std::uint8_t> render_skia_raster_png(
    const Scene& scene, const SkiaRasterOptions& options = {}, std::string* error = nullptr);

/// One `kTextGlyphMissingCode` warning for each text node with characters no
/// packaged font can draw, which a raster capture draws as a box or nothing.
[[nodiscard]] std::vector<LoweringDiagnostic> skia_missing_glyph_diagnostics(
    const Scene& scene, std::string_view font_directory = {});

/// Encodes before opening the destination. A write or close failure returns false.
[[nodiscard]] bool write_skia_raster_png(
    const Scene& scene, const std::filesystem::path& path,
    const SkiaRasterOptions& options = {}, std::string* error = nullptr);

}  // namespace vellum::graphics
