#pragma once

#include <array>
#include <string_view>

namespace vellum::graphics::capture_harness {

/// Whether a GPU adapter draws on the CPU. `device_name` is the adapter's own
/// name (`GpuEvidence::adapter`). The reported type alone does not say it:
/// Windows' software adapter calls itself an integrated GPU.
///
/// A software adapter evaluates a filter's sums in another order when the drawn
/// area changes, which moves the last bit of a channel. A test may allow one
/// step there, and must still prove that a real error is caught with it.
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

}  // namespace vellum::graphics::capture_harness
