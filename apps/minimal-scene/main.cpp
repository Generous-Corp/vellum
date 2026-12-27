#include <vellum/runtime/kernel.hpp>

#if defined(VELLUM_CONSUMER_HAS_GRAPHICS) || defined(VELLUM_CONSUMER_HAS_GPU)
#include <vellum/graphics/color.hpp>
#endif

#if defined(VELLUM_CONSUMER_HAS_GPU)
#include <vellum/graphics/capture_stats.hpp>
#include <vellum/graphics/effect.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>

#if defined(VELLUM_CONSUMER_HAS_GPU_NATIVE_BOOTSTRAP)
#include <vellum/graphics/dawn_native_bootstrap.hpp>
#endif

#include <cstdint>
#include <cmath>
#include <future>
#include <vector>
#endif

#include <cstdio>
#include <string>

namespace {

// Every way out of this program but success says why.
int fail(const char* step, const std::string& reason = {}) {
    std::fprintf(stderr, "minimal-scene: %s%s%s\n", step, reason.empty() ? "" : ": ", reason.c_str());
    return 1;
}

}  // namespace

int main() {
    vellum::runtime::Kernel kernel({.application_id = "dev.vellum.minimal-scene"});
    if (!kernel.start()) return fail("the kernel did not start");

#if defined(VELLUM_CONSUMER_HAS_GRAPHICS) || defined(VELLUM_CONSUMER_HAS_GPU)
    const auto accent = vellum::graphics::Color::hex(0x8A5CFF);
    if (accent.red8() != 0x8A || accent.green8() != 0x5C || accent.blue8() != 0xFF)
        return fail("a colour lost its channels");
#endif

#if defined(VELLUM_CONSUMER_HAS_GPU)
    using namespace vellum::graphics;
    std::string error;
    const std::vector<TextRun> runs{{
        .text = "Installed Jost ",
        .style = {.font_family = "Jost", .font_weight = 400, .font_size = 18.0F},
    }, {
        .text = "Semibold 日本語",
        .style = {.font_family = "Jost", .font_weight = 600, .font_size = 18.0F},
    }};
    struct Measurement {
        TextMetrics metrics;
        std::string error;
    };
    std::vector<std::future<Measurement>> measurements;
    for (int index = 0; index < 4; ++index) {
        measurements.push_back(std::async(std::launch::async, [runs] {
            Measurement result;
            if (!SkiaDawnSurface::measure_text(runs, result.metrics, {}, &result.error)) {
                result.metrics = {};
                if (result.error.empty()) result.error = "no reason given";
            }
            return result;
        }));
    }
    const auto first = measurements.front().get();
    if (!first.error.empty()) return fail("text was not measured", first.error);
    const auto& expected_metrics = first.metrics;
    if (expected_metrics.width <= 0.0F || expected_metrics.ascent <= 0.0F)
        return fail("measured text has no size");
    for (std::size_t index = 1; index < measurements.size(); ++index) {
        const auto [metrics, measure_error] = measurements[index].get();
        if (!measure_error.empty()) return fail("text was not measured", measure_error);
        if (std::abs(metrics.width - expected_metrics.width) > 0.01F ||
            std::abs(metrics.ascent - expected_metrics.ascent) > 0.01F)
            return fail("two threads measured the same text differently");
    }
#if defined(VELLUM_CONSUMER_HAS_GPU_NATIVE_BOOTSTRAP)
#if defined(__APPLE__)
    constexpr const char* kExpectedBackend = "Metal";
#elif defined(_WIN32)
    constexpr const char* kExpectedBackend = "D3D12";
#else
    constexpr const char* kExpectedBackend = "Vulkan";
#endif
    if (!vellum::app_host::register_native_dawn_bootstrap(&error))
        return fail("Dawn was not registered", error);
    auto surface = SkiaDawnSurface::create(
        {.width = 240,
         .height = 160,
         .scale = 1.0F},
        &error);
    if (!surface) return fail("no GPU surface", error);
    const auto evidence = surface->evidence();
    if (!evidence.available || evidence.fallback || evidence.backend != kExpectedBackend) {
        return fail("the GPU surface is not a real one",
                    "wanted " + std::string(kExpectedBackend) + ", got " + evidence.backend + " on " +
                        evidence.adapter + (evidence.available ? "" : ", not available") +
                        (evidence.fallback ? ", a fallback" : ""));
    }
    Scene scene{
        .width = 240.0F,
        .height = 160.0F,
        .background = Color::hex(0x0F172A),
        .root = {
            .id = "consumer/root",
            .kind = SceneNode::Kind::group,
            .bounds = {0.0F, 0.0F, 240.0F, 160.0F},
            .children = {{
                .id = "consumer/card",
                .kind = SceneNode::Kind::rectangle,
                .bounds = {24.0F, 24.0F, 192.0F, 112.0F},
                .fill = Color::hex(0x14B8A6),
                .fill_gradients = {{
                    .angle_degrees = 135.0F,
                    .repeating = true,
                    .repeat_length = 48.0F,
                    .stops = {
                        {.position = 0.0F, .color = Color::hex(0x0F766E)},
                        {.position = 1.0F, .color = Color::hex(0x14B8A6)},
                    },
                }},
                .box_shadows = {{
                    .offset_x = 3.0F,
                    .offset_y = 5.0F,
                    .blur_radius = 8.0F,
                    .spread_radius = 2.0F,
                    .color = Color::hex(0x000000, 0.35F),
                }},
                .corner_radius = 18.0F,
                .children = {{
                    .id = "consumer/label",
                    .kind = SceneNode::Kind::text,
                    .bounds = {18.0F, 32.0F, 156.0F, 40.0F},
                    .text_runs = {{
                        .text = "Vellum ",
                        .style = {.font_family = "Jost", .font_weight = 400,
                                  .font_size = 22.0F, .color = Color::hex(0xFFFFFF)},
                    }, {
                        .text = "SDK",
                        .style = {.font_family = "Jost", .font_weight = 600,
                                  .font_size = 22.0F, .letter_spacing = 1.0F,
                                  .color = Color::hex(0xCCFBF1), .underline = true},
                    }},
                }},
            }},
        },
    };
    if (!surface->render(scene, &error)) return fail("the scene was not drawn", error);
    std::vector<std::uint8_t> rgba;
    std::uint32_t width = 0;
    std::uint32_t height = 0;
    if (!surface->capture_rgba(rgba, width, height, &error))
        return fail("the drawn scene was not read back", error);
    if (!passes_content_floor(analyze_capture_rgba(rgba, width, height)))
        return fail("the drawn scene is empty");
    // The renderer must know a material this program registered, even where the
    // renderer is in another library.
    const MaterialDefinition sheen{
        .id = "dev.vellum.minimal-scene.sheen",
        .provenance = {.owner = "dev.vellum.minimal-scene", .source = "minimal-scene"},
        .component = "sheen",
        .passes = 1U,
    };
    scene.root.children[0].effects = {{.kind = EffectKind::material, .material = sheen.id}};
    if (surface->render(scene, &error)) return fail("an unregistered material was drawn");
    if (!MaterialRegistry::shared().register_extension(sheen, &error) ||
        !surface->render(scene, &error)) {
        return fail("the program's own material was not drawn", error);
    }
#endif
#endif

    return kernel.stop() ? 0 : fail("the kernel did not stop");
}
