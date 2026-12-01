#pragma once

#include <cstddef>
#include <cstdint>

namespace vellum::canvas {

/// Whether the renderer can decode an encoded raster image file.
enum class ImageFileProbe {
    decodes,     ///< Every pixel decoded.
    undecodable, ///< Unreadable, not an image the renderer knows, or truncated.
    unavailable, ///< No raster decoder in this build (no Skia); nothing was checked.
};

/// Decode the encoded bytes @p data fully with the codec the Skia canvas draws
/// images through. A decode that reports success is not enough on its own:
/// Skia fills the rows of a truncated PNG with transparent pixels and still
/// succeeds, so a PNG must also have every chunk whole, every CRC correct, and
/// an IEND. Raster formats only; an SVG is not an encoded raster and reports
/// undecodable. Never call it on the audio or render thread.
ImageFileProbe probe_image_data(const std::uint8_t* data, std::size_t size);

} // namespace vellum::canvas
