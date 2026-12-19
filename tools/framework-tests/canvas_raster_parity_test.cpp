#include "canvas_raster_scene.hpp"
#include "graphite_raster_options.hpp"

#include <vellum/canvas/gradient_interpolation.hpp>

#include <vellum/view/screenshot.hpp>
#include <vellum/view/view.hpp>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdint>
#include <fstream>
#include <string>
#include <utility>
#include <vector>

#ifdef VELLUM_HAS_SKIA
#include "include/core/SkCanvas.h"
#include "include/core/SkColor.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkPaint.h"
#include "include/core/SkSurface.h"
#include "include/core/SkSurfaces.h"
#include "../../framework/core/canvas/src/skia_gradient_compat.hpp"
#endif

namespace {

namespace canvas = vellum::canvas;
using namespace canvas_raster_scene;

class RasterScene final : public vellum::view::View {
public:
    void paint(canvas::Canvas& target) override {
        icon_painted = canvas_raster_scene::paint<canvas::Color, canvas::LineCap>(target);
    }

    bool icon_painted = false;
};

int fail(const char* message) {
    std::fprintf(stderr, "%s\n", message);
    return 1;
}

bool close(float actual, float expected) { return std::abs(actual - expected) <= 0.0025f; }
bool exact_fixture(float actual, float expected) { return std::abs(actual - expected) <= 1.0e-6f; }

int check_rec2020_fixture() {
    const canvas::Color stops[] = {
        canvas::Color::rgba(0.1f, 0.2f, 0.3f),
        canvas::Color::rgba(0.8f, 0.6f, 0.4f),
    };
    const auto method = canvas::GradientInterpolation{canvas::GradientColorSpace::rec2020};
    const auto midpoint = canvas::interpolate_gradient_color(stops[0], stops[1], 0.5f, method);
    constexpr canvas::Color expected_midpoint =
        canvas::Color::rgba(0.47380258f, 0.40477999f, 0.35510483f);
    if (!exact_fixture(midpoint.r, expected_midpoint.r) ||
        !exact_fixture(midpoint.g, expected_midpoint.g) ||
        !exact_fixture(midpoint.b, expected_midpoint.b)) {
        return fail("sampled CSS Rec.2020 midpoint changed");
    }

    std::vector<canvas::Color> sampled;
    std::vector<float> positions;
    canvas::resample_gradient_stops(stops, nullptr, 2, method, 2, sampled, positions);
    if (sampled.size() != 3 || positions.size() != 3 || sampled.front() != stops[0] ||
        sampled.back() != stops[1] || sampled[1] != midpoint) {
        return fail("sampled CSS Rec.2020 endpoints or midpoint changed");
    }

    constexpr canvas::Color gamma24_midpoint =
        canvas::Color::rgba(0.46483206f, 0.40126306f, 0.35518397f);
    if (close(midpoint.r, gamma24_midpoint.r) && close(midpoint.g, gamma24_midpoint.g) &&
        close(midpoint.b, gamma24_midpoint.b)) {
        return fail("Rec.2020 fixture matches the gamma-2.4 negative control");
    }

#ifdef VELLUM_HAS_SKIA
    const SkColor4f native_stops[] = {{stops[0].r, stops[0].g, stops[0].b, 1.0f},
                                      {stops[1].r, stops[1].g, stops[1].b, 1.0f}};
    const SkPoint points[] = {{-0.5f, 0.0f}, {2.5f, 0.0f}};
    auto shader = vellum::canvas::skia_gradient::make_linear(
        points, native_stops, nullptr, 2, SkTileMode::kClamp, method);
    auto surface = SkSurfaces::Raster(SkImageInfo::MakeN32Premul(3, 1));
    if (!shader || !surface) return fail("native Skia Rec.2020 fixture could not be created");
    SkPaint paint;
    paint.setShader(std::move(shader));
    surface->getCanvas()->drawRect({0, 0, 3, 1}, paint);
    std::uint32_t pixels[3] = {};
    if (!surface->readPixels(SkImageInfo::MakeN32Premul(3, 1), pixels, sizeof(pixels), 0, 0))
        return fail("native Skia Rec.2020 fixture could not be read");
    const auto channel = [](std::uint32_t pixel, int shift) {
        return static_cast<float>((pixel >> shift) & 0xffu) / 255.0f;
    };
    if (!close(channel(pixels[0], 16), stops[0].r) || !close(channel(pixels[0], 8), stops[0].g) ||
        !close(channel(pixels[0], 0), stops[0].b) ||
        !close(channel(pixels[1], 16), expected_midpoint.r) ||
        !close(channel(pixels[1], 8), expected_midpoint.g) ||
        !close(channel(pixels[1], 0), expected_midpoint.b) ||
        !close(channel(pixels[2], 16), stops[1].r) || !close(channel(pixels[2], 8), stops[1].g) ||
        !close(channel(pixels[2], 0), stops[1].b)) {
        return fail("native Skia CSS Rec.2020 fixture changed");
    }
#endif
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 2) return fail("expected a raster fixture path");

    if (check_rec2020_fixture() != 0) return 1;

    if (vellum::render::detail::graphite_raster_options().fInternalMultisampleCount !=
        skgpu::graphite::SampleCount::k1) {
        return fail("Graphite editor internal sample count must be 1");
    }

    RasterScene scene;
    std::uint32_t pixel_width = 0;
    std::uint32_t pixel_height = 0;
    const auto rgba = vellum::view::render_to_rgba(scene, width, height, 1.0f,
                                                  &pixel_width, &pixel_height);
    if (pixel_width != width || pixel_height != height || rgba.size() != height * row_bytes) {
        return fail("Skia raster readback has the wrong dimensions");
    }
    if (!scene.icon_painted) return fail("SVG icon draw failed");

    std::ifstream fixture(argv[1], std::ios::binary);
    std::string header(pam_header.size(), '\0');
    if (!fixture.read(header.data(), header.size()) || header != pam_header) {
        return fail("Pulp raster fixture has the wrong PAM header");
    }
    std::vector<std::uint8_t> expected(rgba.size());
    if (!fixture.read(reinterpret_cast<char*>(expected.data()), expected.size()) ||
        fixture.peek() != std::char_traits<char>::eof()) {
        return fail("Pulp raster fixture has the wrong pixel count");
    }

    const auto mismatch = std::mismatch(expected.begin(), expected.end(), rgba.begin());
    if (mismatch.first != expected.end()) {
        const auto offset = static_cast<std::size_t>(mismatch.first - expected.begin());
        std::fprintf(stderr, "RGBA pixel (%zu, %zu), channel %zu: Pulp %u, Vellum %u\n",
                     (offset % row_bytes) / 4, offset / row_bytes, offset % 4,
                     static_cast<unsigned>(*mismatch.first), static_cast<unsigned>(*mismatch.second));
        return 1;
    }
    return 0;
}
