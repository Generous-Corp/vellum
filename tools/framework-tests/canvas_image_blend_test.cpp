// The active blend mode applies to pictures on every image route, and a mode
// set inside save() reverts on restore(). Rasterized on a real Dawn device and
// read back, because a recording that carries the mode can still paint without
// it. Offscreen only; no window is created. The executable exits 77 (skipped)
// when there is no Dawn adapter.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/render/headless_surface.hpp>

#include <unistd.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <functional>
#include <string>
#include <vector>

namespace {

using vellum::canvas::Canvas;
using vellum::canvas::Color;
using vellum::render::HeadlessSurface;
using Blend = Canvas::BlendMode;

// A 4x4 opaque PNG, every pixel (128, 64, 255).
const uint8_t kPng[] = {
    0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d, 0x49, 0x48,
    0x44, 0x52, 0x00, 0x00, 0x00, 0x04, 0x00, 0x00, 0x00, 0x04, 0x08, 0x02, 0x00, 0x00,
    0x00, 0x26, 0x93, 0x09, 0x29, 0x00, 0x00, 0x00, 0x13, 0x49, 0x44, 0x41, 0x54, 0x78,
    0x9c, 0x63, 0x6c, 0x70, 0xf8, 0xcf, 0x00, 0x03, 0x4c, 0x70, 0x16, 0x5e, 0x0e, 0x00,
    0x57, 0xd3, 0x01, 0xc7, 0x64, 0x96, 0x8d, 0xf9, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45,
    0x4e, 0x44, 0xae, 0x42, 0x60, 0x82};

struct Pixel {
    int r = -1, g = -1, b = -1;
};

// Draws over mid grey (128) and returns the centre pixel; -1 if nothing came back.
Pixel over_grey(const std::function<void(Canvas&)>& draw) {
    HeadlessSurface::Config cfg;
    cfg.width = 16;
    cfg.height = 16;
    cfg.clear_r = cfg.clear_g = cfg.clear_b = 128;
    cfg.clear_a = 255;
    std::string err;
    auto surface = HeadlessSurface::create(cfg, &err);
    if (!surface)
        return {};
    const auto rgba = surface->render_rgba([&](Canvas& c) { draw(c); });
    if (rgba.empty() || rgba.width != 16 || rgba.height != 16)
        return {};
    const size_t i = (8u * 16u + 8u) * 4u;
    return {rgba.pixels[i], rgba.pixels[i + 1], rgba.pixels[i + 2]};
}

bool within_tolerance(const Pixel& p, int r, int g, int b) {
    const bool ok = std::abs(p.r - r) <= 3 && std::abs(p.g - g) <= 3 && std::abs(p.b - b) <= 3;
    if (!ok)
        std::fprintf(stderr, "  got %d,%d,%d wanted %d,%d,%d\n", p.r, p.g, p.b, r, g, b);
    return ok;
}

bool is_plain(const Pixel& p) { return within_tolerance(p, 128, 64, 255); }
bool is_multiplied(const Pixel& p) { return within_tolerance(p, 64, 32, 128); }
bool is_added(const Pixel& p) { return within_tolerance(p, 255, 192, 255); }

bool draw_picture(Canvas& c) {
    return c.draw_image_from_data(kPng, sizeof kPng, 0, 0, 16, 16);
}

struct TempPng {
    std::filesystem::path path = std::filesystem::temp_directory_path() /
                                 ("vellum-image-blend-" + std::to_string(::getpid()) + ".png");
    TempPng() {
        std::ofstream(path, std::ios::binary)
            .write(reinterpret_cast<const char*>(kPng), sizeof kPng);
    }
    ~TempPng() {
        std::error_code ignored;
        std::filesystem::remove(path, ignored);
    }
};

FRAMEWORK_TEST(every_image_route_takes_the_active_blend_mode) {
    const TempPng file;
    const std::string path = file.path.string();
    struct Route {
        const char* name;
        std::function<bool(Canvas&)> draw;
    };
    const std::vector<Route> routes = {
        {"data", draw_picture},
        {"file", [&](Canvas& c) { return c.draw_image_from_file(path, 0, 0, 16, 16); }},
        {"data rect",
         [](Canvas& c) {
             return c.draw_image_from_data_rect(kPng, sizeof kPng, 1, 1, 2, 2, 0, 0, 16, 16);
         }},
        {"static data rect",
         [](Canvas& c) {
             return c.draw_image_from_static_data_rect(kPng, sizeof kPng, 1, 1, 2, 2, 0, 0, 16, 16);
         }},
        {"file rect",
         [&](Canvas& c) { return c.draw_image_from_file_rect(path, 1, 1, 2, 2, 0, 0, 16, 16); }},
        {"keyed data",
         [](Canvas& c) {
             return c.draw_image_from_keyed_data("blend", kPng, sizeof kPng, 0, 0, 16, 16);
         }},
        {"keyed data rect",
         [](Canvas& c) {
             return c.draw_image_from_keyed_data_rect("blend", kPng, sizeof kPng, 1, 1, 2, 2, 0, 0,
                                                      16, 16);
         }},
        {"svg",
         [](Canvas& c) {
             return c.draw_svg("<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"4\" height=\"4\">"
                               "<rect width=\"4\" height=\"4\" fill=\"#8040ff\"/></svg>",
                               0, 0, 16, 16);
         }},
    };
    for (const auto& route : routes) {
        std::fprintf(stderr, "  route: %s\n", route.name);
        bool drawn = true;
        const auto with = [&](Blend mode) {
            return over_grey([&](Canvas& c) {
                c.set_blend_mode(mode);
                drawn = route.draw(c) && drawn;
            });
        };
        CHECK(is_plain(with(Blend::source_over)));
        CHECK(is_multiplied(with(Blend::multiply)));
        CHECK(is_added(with(Blend::lighter)));
        CHECK(drawn);
    }
}

FRAMEWORK_TEST(restore_brings_back_the_earlier_blend_mode) {
    // For a picture and for a fill, which reads the same state.
    CHECK(is_plain(over_grey([](Canvas& c) {
        c.save();
        c.set_blend_mode(Blend::multiply);
        c.restore();
        draw_picture(c);
    })));
    CHECK(is_plain(over_grey([](Canvas& c) {
        c.save();
        c.set_blend_mode(Blend::multiply);
        c.restore();
        c.set_fill_color(Color{128 / 255.0f, 64 / 255.0f, 1.0f, 1.0f});
        c.fill_rect(0, 0, 16, 16);
    })));
    // The outer mode was not the default, and the inner scope changed it twice.
    CHECK(is_multiplied(over_grey([](Canvas& c) {
        c.set_blend_mode(Blend::multiply);
        c.save();
        c.set_blend_mode(Blend::lighter);
        c.set_blend_mode(Blend::source_over);
        c.restore();
        draw_picture(c);
    })));
}

FRAMEWORK_TEST(restore_to_count_unwinds_nested_blend_modes) {
    CHECK(is_added(over_grey([](Canvas& c) {
        c.set_blend_mode(Blend::lighter);
        const int depth = c.save_count();
        c.save();
        c.set_blend_mode(Blend::multiply);
        c.save();
        c.set_blend_mode(Blend::source_over);
        c.restore_to_count(depth);
        draw_picture(c);
    })));
}

FRAMEWORK_TEST(a_mode_set_after_restore_stays) {
    CHECK(is_multiplied(over_grey([](Canvas& c) {
        c.save();
        c.set_blend_mode(Blend::lighter);
        c.restore();
        c.set_blend_mode(Blend::multiply);
        c.save();
        c.restore();
        draw_picture(c);
    })));
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    HeadlessSurface::Config cfg;
    cfg.width = 16;
    cfg.height = 16;
    std::string err;
    auto probe = HeadlessSurface::create(cfg, &err);
    if (!probe)
        return framework_test::gpu_unavailable("no headless GPU surface", err.c_str());
    probe.reset();
    return framework_test::run_all();
}
