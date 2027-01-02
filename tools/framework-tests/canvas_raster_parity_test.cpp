#include "canvas_raster_scene.hpp"
#include "graphite_raster_options.hpp"

#include <vellum/canvas/canvas.hpp>
#include <vellum/canvas/gradient_interpolation.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/view.hpp>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdint>
#include <fstream>
#include <initializer_list>
#include <numbers>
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

constexpr float pi = std::numbers::pi_v<float>;
constexpr float turn = 2 * pi;

template <typename Draw>
class ArcScene final : public vellum::view::View {
public:
    explicit ArcScene(Draw draw) : draw_(draw) {}

    void paint(canvas::Canvas& target) override {
        target.set_fill_color(canvas::Color::rgba8(0, 0, 0));
        target.fill_rect(0, 0, 64, 64);
        target.set_fill_color(canvas::Color::rgba8(255, 255, 255));
        target.set_stroke_color(canvas::Color::rgba8(255, 255, 255));
        target.set_line_width(3);
        target.begin_path();
        draw_(target);
    }

private:
    Draw draw_;
};

struct ArcPixel {
    int x, y;
    int min_red, max_red;
};

template <typename Draw>
bool check_arc(const char* name, Draw draw, std::initializer_list<ArcPixel> samples) {
    ArcScene scene(draw);
    uint32_t width = 0, height = 0;
    const auto rgba = vellum::view::render_to_rgba(scene, 64, 64, 1, &width, &height);
    if (width != 64 || height != 64 || rgba.size() != 64 * 64 * 4) {
        std::fprintf(stderr, "%s: could not read raster pixels\n", name);
        return false;
    }
    bool ok = true;
    for (const auto& sample : samples) {
        const int red = rgba[(sample.y * width + sample.x) * 4];
        if (red < sample.min_red || red > sample.max_red) {
            std::fprintf(stderr, "%s at (%d, %d): red %d, expected %d to %d\n",
                         name, sample.x, sample.y, red, sample.min_red, sample.max_red);
            ok = false;
        }
    }
    return ok;
}

bool check_full_turns() {
    bool ok = check_arc("full circle fill", [](canvas::Canvas& c) {
        c.arc(32, 32, 16, 0, turn, false);
        c.fill_current_path();
    }, {{32, 32, 255, 255}, {16, 16, 0, 0}});

    for (bool anticlockwise : {false, true}) {
        ok &= check_arc(anticlockwise ? "counterclockwise winding" : "clockwise winding",
                        [=](canvas::Canvas& c) {
            const float first_y = anticlockwise ? 5 : 59;
            const float opposite_y = anticlockwise ? 59 : 5;
            c.move_to(5, first_y);
            c.line_to(59, first_y);
            c.line_to(59, opposite_y);
            c.line_to(5, opposite_y);
            c.close_path();
            c.move_to(32, 48);
            c.arc(32, 32, 16, pi / 2, pi / 2 + (anticlockwise ? -turn : turn), anticlockwise);
            c.fill_current_path(canvas::FillRule::nonzero);
        }, {{32, 32, 0, 0}, {8, 8, 255, 255}});
    }

    ok &= check_arc("full circle stroke and connecting lines", [](canvas::Canvas& c) {
        c.move_to(6, 48);
        c.arc(32, 32, 16, pi / 2, pi / 2 + turn, false);
        c.line_to(58, 48);
        c.stroke_current_path();
    }, {{32, 16, 255, 255}, {18, 48, 255, 255}, {46, 48, 255, 255}, {32, 32, 0, 0}});

    ok &= check_arc("full circle gradient", [](canvas::Canvas& c) {
        c.arc(32, 32, 20, 0, turn, false);
        const canvas::Color stops[] = {canvas::Color::rgba8(255, 255, 255),
                                       canvas::Color::rgba8(96, 96, 96)};
        const float positions[] = {0, 1};
        c.set_fill_gradient_linear(12, 32, 52, 32, stops, positions, 2);
        c.fill_current_path();
    }, {{22, 32, 210, 216}, {32, 32, 170, 176}, {42, 32, 130, 136}, {9, 32, 0, 0}});

    ok &= check_arc("arc just short of a turn", [](canvas::Canvas& c) {
        c.set_line_width(1);
        c.arc(32.5f, 32.5f, 20, 0, -turn + 0.18f, true);
        c.stroke_current_path();
    }, {{12, 32, 100, 255}, {52, 34, 0, 0}});

    for (bool anticlockwise : {false, true}) {
        ok &= check_arc(anticlockwise ? "negative sweep beyond one turn" : "sweep beyond one turn",
                        [=](canvas::Canvas& c) {
            c.arc(32, 32, 16, 0, (anticlockwise ? -1 : 1) * (turn + pi / 2), anticlockwise);
            c.fill_current_path(canvas::FillRule::evenodd);
        }, {{44, 36, 255, 255}, {32, 22, 255, 255}, {16, 16, 0, 0}});
    }

    ok &= check_arc("full ellipse", [](canvas::Canvas& c) {
        c.ellipse(32, 32, 18, 8, 0, 0, turn, false);
        c.fill_current_path();
    }, {{46, 32, 255, 255}, {32, 46, 0, 0}});

    ok &= check_arc("rotated full ellipse", [](canvas::Canvas& c) {
        c.ellipse(32, 32, 18, 8, pi / 2, 0.5f, 0.5f - turn, true);
        c.fill_current_path();
    }, {{32, 46, 255, 255}, {46, 32, 0, 0}});

    return ok;
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 2) return fail("expected a raster fixture path");

    if (!check_full_turns()) return 1;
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
