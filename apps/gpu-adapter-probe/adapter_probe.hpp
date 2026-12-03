#pragma once

// The verdict rules of vellum-gpu-adapter-probe, kept apart from the GPU so a
// test can drive them with any evidence and frame. `vellum diagnose-gpu`
// (docs/cli/contract.md) parses the report this prints.

#include <vellum/graphics/skia_dawn_surface.hpp>

#include <cstdint>
#include <span>
#include <string>
#include <vector>

namespace vellum::gpu_probe {

/// The probe scene: a dark field with two cards in distinct colors, drawn at
/// scale 1 so scene units are pixels.
inline constexpr std::uint32_t kSceneWidth = 120;
inline constexpr std::uint32_t kSceneHeight = 60;
inline constexpr std::uint32_t kBackground = 0x111827;
inline constexpr std::uint32_t kLeftCard = 0x2563EB;
inline constexpr std::uint32_t kRightCard = 0xDC2626;

/// A pixel the frame must show, and the color it must have.
struct Swatch final {
    const char* name;
    std::uint32_t x;
    std::uint32_t y;
    std::uint32_t rgb;
};

/// One point on the field and the middle of each card.
[[nodiscard]] std::span<const Swatch> swatches() noexcept;

/// How far a channel may drift from the swatch and still match.
inline constexpr int kChannelTolerance = 12;

enum class Verdict { pass, fail, unavailable };

struct Report final {
    Verdict verdict = Verdict::unavailable;
    std::string reason;
    graphics::GpuEvidence evidence;
    int swatches_checked = 0;
    int swatches_mismatched = 0;
};

/// A captured RGBA8 frame, row-major with no padding.
struct Frame final {
    std::vector<std::uint8_t> rgba;
    std::uint32_t width = 0;
    std::uint32_t height = 0;
};

/// Judges the evidence and, when there is one, the captured frame. No adapter
/// is `unavailable`. A software fallback, an unnamed adapter, renderer or
/// backend, a missing or wrongly sized frame, or a swatch off by more than
/// kChannelTolerance is `fail`. Anything else is `pass`.
[[nodiscard]] Report classify(const graphics::GpuEvidence& evidence, const Frame* frame);

/// The report as one `pulp.gpu-adapter-probe.v1` JSON line, without a newline.
[[nodiscard]] std::string to_json(const Report& report);

/// 0 pass, 1 fail, 2 unavailable: the exit code `vellum diagnose-gpu` expects.
[[nodiscard]] int exit_code(Verdict verdict) noexcept;

}  // namespace vellum::gpu_probe
