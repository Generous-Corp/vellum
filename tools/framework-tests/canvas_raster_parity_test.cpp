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
#include <vector>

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

class GradientScene final : public vellum::view::View {
public:
    void paint(canvas::Canvas& target) override {
        target.set_gradient_interpolation(method_);
        target.set_fill_gradient_linear(0.5f, 0.0f, 2.5f, 0.0f, stops_, positions_, 2);
        target.fill_rect(0.0f, 0.0f, 3.0f, 1.0f);
    }

private:
    const canvas::GradientInterpolation method_{canvas::GradientColorSpace::rec2020,
                                                canvas::GradientHueMethod::shorter};
    const canvas::Color stops_[2] = {
        canvas::Color::rgba(0.1f, 0.2f, 0.3f),
        canvas::Color::rgba(0.8f, 0.6f, 0.4f),
    };
    const float positions_[2] = {0.0f, 1.0f};
};

bool check_pixel(const std::vector<std::uint8_t>& rgba, std::size_t index,
                 const canvas::Color& expected) {
    const std::size_t offset = index * 4;
    return offset + 3 < rgba.size() && close(rgba[offset] / 255.0f, expected.r) &&
           close(rgba[offset + 1] / 255.0f, expected.g) &&
           close(rgba[offset + 2] / 255.0f, expected.b) && rgba[offset + 3] == 255;
}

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

    GradientScene scene;
    std::uint32_t pixel_width = 0;
    std::uint32_t pixel_height = 0;
    const auto rgba = vellum::view::render_to_rgba(scene, 3, 1, 1.0f, &pixel_width, &pixel_height);
    if (pixel_width != 3 || pixel_height != 1 || rgba.size() != 12) {
        return fail("native CSS Rec.2020 fixture could not be read");
    }
    if (!check_pixel(rgba, 0, stops[0]) || !check_pixel(rgba, 1, expected_midpoint) ||
        !check_pixel(rgba, 2, stops[1])) {
        return fail("native CSS Rec.2020 fixture changed");
    }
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
