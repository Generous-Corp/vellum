#include <vellum/graphics/capture_stats.hpp>

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <unordered_map>

namespace vellum::graphics {

std::optional<std::size_t> checked_image_byte_count(
    std::uint32_t width,
    std::uint32_t height,
    std::size_t bytes_per_pixel) noexcept {
    if (width == 0 || height == 0 || bytes_per_pixel == 0) {
        return std::nullopt;
    }

    constexpr auto maximum = std::numeric_limits<std::size_t>::max();
    const auto wide_width = static_cast<std::size_t>(width);
    const auto wide_height = static_cast<std::size_t>(height);
    if (wide_height > maximum / wide_width) {
        return std::nullopt;
    }
    const auto pixel_count = wide_width * wide_height;
    if (bytes_per_pixel > maximum / pixel_count) {
        return std::nullopt;
    }
    return pixel_count * bytes_per_pixel;
}

CaptureStats analyze_capture_rgba(
    std::span<const std::uint8_t> rgba,
    std::uint32_t width,
    std::uint32_t height) {
    const auto byte_count = checked_image_byte_count(width, height, 4U);
    if (!byte_count || rgba.size() != *byte_count) {
        throw std::invalid_argument("RGBA capture size does not match its dimensions");
    }
    const auto pixel_count = *byte_count / 4U;

    CaptureStats stats{};
    stats.pixel_count = pixel_count;
    std::unordered_map<std::uint32_t, std::size_t> color_counts;
    color_counts.reserve(std::min<std::size_t>(pixel_count, 4096U));
    double luminance_sum = 0.0;
    double luminance_square_sum = 0.0;

    for (std::size_t index = 0; index < pixel_count; ++index) {
        const auto offset = index * 4U;
        const auto color =
            (static_cast<std::uint32_t>(rgba[offset]) << 24U) |
            (static_cast<std::uint32_t>(rgba[offset + 1]) << 16U) |
            (static_cast<std::uint32_t>(rgba[offset + 2]) << 8U) |
            rgba[offset + 3];
        ++color_counts[color];
        stats.opaque_pixels += rgba[offset + 3] >= 250U ? 1U : 0U;
        const double luminance =
            0.2126 * rgba[offset] + 0.7152 * rgba[offset + 1] +
            0.0722 * rgba[offset + 2];
        luminance_sum += luminance;
        luminance_square_sum += luminance * luminance;
    }
    stats.unique_colors = color_counts.size();
    const auto dominant = std::max_element(
        color_counts.begin(), color_counts.end(),
        [](const auto& left, const auto& right) { return left.second < right.second; });
    stats.non_background_pixels = pixel_count - dominant->second;
    const double mean = luminance_sum / static_cast<double>(pixel_count);
    const double variance = std::max(
        0.0, luminance_square_sum / static_cast<double>(pixel_count) - mean * mean);
    stats.luminance_standard_deviation = std::sqrt(variance);
    return stats;
}

bool passes_content_floor(const CaptureStats& stats,
                          std::optional<std::size_t> reference_content) noexcept {
    if (stats.pixel_count == 0) {
        return false;
    }
    const auto opaque_ratio =
        static_cast<double>(stats.opaque_pixels) / static_cast<double>(stats.pixel_count);
    const auto default_minimum = static_cast<std::size_t>(
        std::ceil(static_cast<double>(stats.pixel_count) * 0.005));
    if (reference_content && *reference_content > stats.pixel_count) return false;
    const auto reference_minimum = reference_content
        ? *reference_content - *reference_content / 10U : default_minimum;
    const auto minimum_content = std::max<std::size_t>(
        256U, std::min(default_minimum, reference_minimum));
    return stats.unique_colors >= 4 &&
           stats.luminance_standard_deviation >= 0.05 &&
           opaque_ratio >= 0.90 &&
           stats.non_background_pixels >= minimum_content;
}

}  // namespace vellum::graphics
