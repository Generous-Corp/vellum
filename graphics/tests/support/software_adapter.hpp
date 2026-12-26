#pragma once

#include <array>
#include <cstddef>
#include <string_view>

namespace vellum::graphics::capture_harness {

/// Whether a GPU adapter draws on the CPU. `device_name` is the adapter's own
/// name (`GpuEvidence::adapter`). The reported type alone does not say it:
/// Windows' software adapter calls itself an integrated GPU.
///
/// A software adapter evaluates a filter's sums in another order when the drawn
/// area changes, which moves the last bit of a channel. `software_rounding`
/// says how much of that a test may allow.
[[nodiscard]] constexpr bool is_software_adapter(std::string_view device_name,
                                                 bool reports_cpu_type = false) noexcept {
    constexpr std::array<std::string_view, 4> kNames = {
        "llvmpipe",                       // Mesa's Vulkan driver, also called lavapipe
        "lavapipe",
        "SwiftShader",                    // Dawn's and Chrome's Vulkan fallback
        "Microsoft Basic Render Driver",  // Direct3D 12's WARP
    };
    if (reports_cpu_type) return true;
    for (const auto name : kNames) {
        if (device_name.find(name) != std::string_view::npos) return true;
    }
    return false;
}

/// How far two images may differ and still count as the same.
struct RoundingAllowance final {
    int levels = 0;          // the most one channel of one pixel may differ
    std::size_t pixels = 0;  // how many pixels may differ at all

    [[nodiscard]] constexpr bool covers(int largest_difference,
                                        std::size_t differing_pixels) const noexcept {
        return differing_pixels == 0 ||
            (largest_difference <= levels && differing_pixels <= pixels);
    }
};

/// One level in at most 0.01% of an image's pixels. Use it by itself in a
/// negative control, on every adapter: a real error has to fail even with it.
[[nodiscard]] constexpr RoundingAllowance software_rounding(std::size_t image_pixels) noexcept {
    return {.levels = 1, .pixels = image_pixels / 10000U};
}

/// What a test may allow on this adapter: nothing on hardware.
[[nodiscard]] constexpr RoundingAllowance rounding_allowance(std::string_view device_name,
                                                             std::size_t image_pixels) noexcept {
    return is_software_adapter(device_name) ? software_rounding(image_pixels)
                                            : RoundingAllowance{};
}

}  // namespace vellum::graphics::capture_harness
