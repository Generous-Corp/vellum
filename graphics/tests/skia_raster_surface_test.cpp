#include <vellum/graphics/scene.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/graphics/skia_raster_surface.hpp>

#include <array>
#include <cmath>
#include <cstddef>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>
#include <limits>
#include <utility>

namespace {

using namespace vellum::graphics;
using Pixel = std::array<std::uint8_t, 4>;

void require(bool condition, std::string_view message) {
    if (condition) return;
    std::cerr << message << '\n';
    std::exit(1);
}

Pixel pixel_at(const SkiaRasterFrame& frame, std::size_t x, std::size_t y) {
    const auto index = (y * frame.width + x) * 4U;
    require(index + 4U <= frame.pixels.size(), "Pixel outside raster capture");
    return {frame.pixels[index], frame.pixels[index + 1U],
            frame.pixels[index + 2U], frame.pixels[index + 3U]};
}

Scene scene_fixture() {
    Scene scene;
    scene.width = 32;
    scene.height = 24;
    scene.background = Color::hex(0x1e1e2e);
    scene.root.id = "root";
    scene.root.children.push_back({
        .id = "control",
        .kind = SceneNode::Kind::rectangle,
        .bounds = {2, 3, 12, 10},
        .fill = Color::hex(0xdc3428),
    });
    return scene;
}

void check_capture(const Scene& scene, const std::filesystem::path& build_dir) {
    constexpr Pixel background{30, 30, 46, 255};
    constexpr Pixel control{220, 52, 40, 255};
    std::string error;
    for (unsigned scale : {1U, 2U, 3U, 4U}) {
        const SkiaRasterOptions options{.scale = static_cast<float>(scale)};
        const auto frame = render_skia_raster_rgba(scene, options, &error);
        require(error.empty(), error);
        require(frame.width == 32U * scale && frame.height == 24U * scale,
                "RGBA dimensions must scale with the requested DPR");
        require(frame.pixels.size() == std::size_t{frame.width} * frame.height * 4U,
                "RGBA must have four tightly packed channels per pixel");
        require(pixel_at(frame, 0, 0) == background, "Capture must paint the scene background");
        require(pixel_at(frame, 4U * scale, 6U * scale) == control,
                "Capture must paint the scaled child at its logical position");
        require(pixel_at(frame, 4U * scale, 18U * scale) == background,
                "RGBA rows must run from the top of the scene to the bottom");

        const auto png = render_skia_raster_png(scene, options, &error);
        require(error.empty(), error);
        const auto asset = SkiaDawnSurface::decode_image_asset(png, {}, &error);
        require(asset != nullptr, error);
        require(asset->width == frame.width && asset->height == frame.height,
                "PNG dimensions must match the raw capture");
        require(asset->premultiplied_rgba == frame.pixels, "PNG must encode the painted RGBA");

        if (scale == 1U) {
            auto image_scene = scene;
            image_scene.images = {asset};
            image_scene.root.children = {{
                .id = "capture-image",
                .kind = SceneNode::Kind::image,
                .bounds = {0, 0, 32, 24},
                .image = ImageReference{.content_hash = asset->content_hash,
                                        .fit = ImageFit::fill, .sampling = ImageSampling::nearest},
            }};
            require(render_skia_raster_rgba(image_scene, {}, &error).pixels == frame.pixels,
                    "A raster surface must draw decoded images without a Dawn device");
        }
    }

    const auto path = build_dir / "skia-raster-surface-test.png";
    require(write_skia_raster_png(scene, path, {}, &error), error);
    std::ifstream input(path, std::ios::binary);
    const std::vector<std::uint8_t> file{std::istreambuf_iterator<char>(input), {}};
    input.close();
    std::filesystem::remove(path);
    require(file == render_skia_raster_png(scene), "The file must contain the deterministic PNG");
    require(!write_skia_raster_png(scene, build_dir, {}, &error) && !error.empty(),
            "Opening a directory as a PNG must report failure");
}

void check_empty_and_invalid(Scene scene) {
    scene.root.children.clear();
    const auto frame = render_skia_raster_rgba(scene);
    require(pixel_at(frame, 15, 12) == Pixel{30, 30, 46, 255},
            "An empty tree must render its background");
    require(!render_skia_raster_png(scene).empty(), "An empty tree must encode to PNG");
    const auto fractional = render_skia_raster_rgba(scene, {.scale = 0.6F});
    require(fractional.width == 19U && fractional.height == 14U,
            "Fractional device dimensions must truncate to whole pixels");

    for (const float scale : {0.0F, -1.0F, 0.001F, 1.0e20F, 10000.0F,
                              std::numeric_limits<float>::quiet_NaN()}) {
        std::string error;
        const auto invalid = render_skia_raster_rgba(scene, {.scale = scale}, &error);
        require(invalid.width == 0 && invalid.height == 0 && invalid.pixels.empty() &&
                    !error.empty(),
                "An invalid capture must return no pixels or dimensions and report an error");
    }
    scene.scene_version = std::numeric_limits<std::uint32_t>::max();
    require(render_skia_raster_png(scene).empty(), "Unsupported scenes must fail capture");
}

void check_alpha_and_effect(Scene scene) {
    scene.background = Color::rgba(0, 0, 0, 0);
    auto& control = scene.root.children.front();
    control.fill = Color::rgba(1, 0, 0, 0.5F);
    const auto frame = render_skia_raster_rgba(scene);
    require(pixel_at(frame, 4, 6) == Pixel{128, 0, 0, 128},
            "RGBA must store premultiplied colour");
    control.effects = {{.kind = EffectKind::blur, .sigma = 2.0F}};
    std::string error;
    const auto blurred = render_skia_raster_rgba(scene, {}, &error);
    require(error.empty(), error);
    require(pixel_at(blurred, 1, 7)[3] > 0U && pixel_at(blurred, 2, 7)[3] < 128U,
            "Blur must soften the edge and paint outside the rectangle");
}

/// Draws text as Pulp's font goldens do: 14 px, black on white, in 128 by 32
/// pixels. Returns the pixels with ink and their summed darkness.
std::pair<double, double> golden_ink(const std::string& text, int weight, float top) {
    Scene scene;
    scene.width = 128;
    scene.height = 32;
    scene.background = Color::hex(0xFFFFFF);
    scene.root.id = "root";
    scene.root.children.push_back({
        .id = "text",
        .kind = SceneNode::Kind::text,
        .bounds = {4, top, 120, 24},
        .fill = Color::hex(0x000000),
        .text = text,
        .font_size = 14.0F,
        .font_family = "Inter",
        .font_weight = weight,
    });
    std::string error;
    const auto frame = render_skia_raster_rgba(scene, {}, &error);
    require(error.empty(), error);
    std::pair<double, double> found{0.0, 0.0};
    for (std::size_t index = 0; index < frame.pixels.size(); index += 4U) {
        found.first += frame.pixels[index] < 255U ? 1.0 : 0.0;
        found.second += 255.0 - frame.pixels[index];
    }
    return found;
}

/// Pulp accepts a digest within 5%.
[[maybe_unused]] void require_golden(std::pair<double, double> found, double ink, double darkness,
                    const std::string& name) {
    require(std::abs(found.first - ink) <= ink * 0.05 &&
                std::abs(found.second - darkness) <= darkness * 0.05,
            name + " must match Pulp's golden; found ink " + std::to_string(found.first) +
                ", darkness " + std::to_string(found.second));
}

void check_packaged_fallback_weight() {
    // Noto Sans JP sets its baseline 16.24 below the top at 14 px, which puts
    // it at Pulp's 22.
    const std::string text = "\u65e5\u672c\u8a9e";
    const auto light = golden_ink(text, 100, 5.76F);
    const auto normal = golden_ink(text, 400, 5.76F);
    const auto bold = golden_ink(text, 700, 5.76F);
#if defined(__APPLE__)
    // These digests are Pulp's macOS ones; other platforms rasterize differently.
    require_golden(normal, 365.0, 46850.0, "Regular Japanese");
    require_golden(golden_ink("Hello", 400, 5.76F), 210.0, 30518.0, "Regular Inter");
#endif
    require(normal.second > light.second * 1.1, "Regular Japanese is heavier than thin");
    require(bold.second > normal.second * 1.1, "Bold Japanese is heavier than regular");
}

}  // namespace

int main(int argc, char** argv) {
    require(argc == 2, "Expected the test build directory");
    const auto scene = scene_fixture();
    check_capture(scene, argv[1]);
    check_empty_and_invalid(scene);
    check_alpha_and_effect(scene);
    check_packaged_fallback_weight();
}
