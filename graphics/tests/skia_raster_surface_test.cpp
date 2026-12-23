#include <vellum/graphics/scene.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/graphics/skia_raster_surface.hpp>

#include <array>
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
        require(frame.pixels.size() == frame.width * frame.height * 4U,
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

void check_packaged_fallback_weight() {
    const auto capture_weight = [](int weight) {
        Scene scene;
        scene.width = 240;
        scene.height = 64;
        scene.background = Color::hex(0x000000);
        scene.root.id = "root";
        scene.root.children.push_back({
            .id = "mixed-script",
            .kind = SceneNode::Kind::text,
            .bounds = {8, 8, 224, 48},
            .fill = Color::hex(0xFFFFFF),
            .text = "Inter 日本語",
            .font_size = 16.0F,
            .font_family = "Inter",
            .font_weight = weight,
        });
        std::string error;
        const auto frame = render_skia_raster_rgba(scene, {}, &error);
        require(error.empty(), error);
        std::size_t ink = 0;
        std::uint64_t darkness = 0;
        for (std::size_t index = 0; index < frame.pixels.size(); index += 4U) {
            const auto value = frame.pixels[index];
            if (value == 0U) continue;
            ++ink;
            darkness += value;
        }
        return std::pair{ink, darkness};
    };
    const auto light = capture_weight(100);
    const auto normal = capture_weight(400);
    const auto bold = capture_weight(700);
    constexpr std::size_t kPulpInk = 365U;
    constexpr std::uint64_t kPulpDarkness = 46850U;
    require(normal.first >= kPulpInk * 0.95 && normal.second >= kPulpDarkness * 0.95,
            "Normal-weight packaged CJK fallback reaches the Pulp golden floor");
    require(normal.first > light.first * 1.1 && normal.second > light.second * 1.1,
            "Normal-weight packaged CJK fallback applies wght=400");
    require(bold.first > normal.first * 1.1 && bold.second > normal.second * 1.1,
            "Bold packaged CJK fallback applies wght=700");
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
