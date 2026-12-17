#include "../src/skia_dawn_surface_testing.hpp"
#include "support/gpu_test_environment.hpp"
#include "support/scene_capture_harness.hpp"

#include <vellum/graphics/skia_dawn_surface.hpp>

#include <algorithm>
#include <array>
#include <cstdint>
#include <iostream>
#include <string>
#include <vector>

namespace {

using namespace vellum::graphics;
namespace harness = vellum::graphics::capture_harness;
namespace hooks = vellum::graphics::testing;

int failures = 0;

void expect(bool ok, const std::string& label, const std::string& detail = {}) {
    std::cout << (ok ? "PASS " : "FAIL ") << label;
    if (!detail.empty()) std::cout << ": " << detail;
    std::cout << '\n';
    if (!ok) ++failures;
}

struct RestoreBatching final {
    bool saved = hooks::rectangle_batching_enabled();
    ~RestoreBatching() { hooks::set_rectangle_batching(saved); }
};

Scene rectangles(std::size_t count = 600U) {
    Scene scene;
    scene.width = 320.0F;
    scene.height = 240.0F;
    scene.background = Color::hex(0x172033);
    scene.root = {.id = "root", .kind = SceneNode::Kind::group,
                  .bounds = {0.0F, 0.0F, scene.width, scene.height}};
    for (std::size_t index = 0; index < count; ++index) {
        scene.root.children.push_back({
            .id = "rect-" + std::to_string(index),
            .kind = SceneNode::Kind::rectangle,
            .bounds = {static_cast<float>(index % 30U) * 10.0F,
                       static_cast<float>(index / 30U) * 10.0F, 8.0F, 8.0F},
            .fill = Color::rgba(0.123F, 0.587F, 0.941F),
        });
    }
    return scene;
}

bool capture(SkiaDawnSurface& surface, harness::CaptureResult& result, std::string& error) {
    result.ok = surface.capture_rgba(result.rgba, result.pixel_width, result.pixel_height, &error);
    return result.ok;
}

void compare(const std::string& label, const Scene& scene, float scale,
             std::uint64_t expected_rectangles, bool cache = false) {
    auto created = harness::create_gpu_surface({.width = 320U, .height = 240U, .scale = scale});
    if (!created.surface) {
        expect(false, label + " surface", created.status.message);
        return;
    }
    auto& surface = *created.surface;
    if (!cache) surface.set_layer_cache_policy({.enabled = false});
    std::string error;
    harness::CaptureResult individual;
    harness::CaptureResult batched;
    hooks::set_rectangle_batching(false);
    const auto before_individual = hooks::rectangle_batch_counters();
    if (!surface.render(scene, &error) || !capture(surface, individual, error)) {
        expect(false, label + " individual render", error);
        return;
    }
    expect(hooks::rectangle_batch_counters().batches == before_individual.batches,
           label + " disabled control");
    const auto individual_stats = surface.frame_stats();
    hooks::set_rectangle_batching(true);
    const auto before = hooks::rectangle_batch_counters();
    if (!surface.render(scene, &error) || !capture(surface, batched, error)) {
        expect(false, label + " batched render", error);
        return;
    }
    const auto after = hooks::rectangle_batch_counters();
    expect(after.rectangles - before.rectangles == expected_rectangles,
           label + " batch eligibility",
           std::to_string(after.batches - before.batches) + " batches, " +
           std::to_string(after.rectangles - before.rectangles) + " rectangles");
    const auto parity = harness::assert_identical(individual, batched);
    expect(static_cast<bool>(parity), label + " exact RGBA parity", parity.message);
    bool visible = false;
    for (std::size_t pixel = 0; pixel + 3U < batched.rgba.size(); pixel += 4U) {
        if (batched.rgba[pixel] != scene.background.red8() ||
            batched.rgba[pixel + 1U] != scene.background.green8() ||
            batched.rgba[pixel + 2U] != scene.background.blue8()) {
            visible = true;
            break;
        }
    }
    expect(visible, label + " visible paint");
    if (!cache) {
        // These existing counters count logical commands, not Skia submissions.
        expect(individual_stats.paint_command_draws == surface.frame_stats().paint_command_draws &&
                   individual_stats.paint_commands_recorded ==
                       surface.frame_stats().paint_commands_recorded,
               label + " command accounting");
    }
}

void fallback_checks() {
    const auto base = rectangles(2U);
    {
        auto scene = base;
        scene.root.children[1].fill = Color::hex(0xF07A45);
        compare("different colors", scene, 1.0F, 0U);
    }
    for (const std::string variant : {"fractional", "rounded", "corners", "transform",
                                     "alpha", "opacity", "gradient", "shadow", "border"}) {
        auto scene = base;
        for (auto& node : scene.root.children) {
            if (variant == "fractional") node.bounds.x += 0.25F;
            if (variant == "rounded") node.corner_radius = 3.0F;
            if (variant == "corners") node.corner_radii = CornerRadii{2.0F, 0.0F, 1.0F, 0.0F};
            if (variant == "transform") node.transform = translation(2.0F, 0.0F);
            if (variant == "alpha") node.fill.alpha = 0.5F;
            if (variant == "opacity") node.opacity = 0.5F;
            if (variant == "gradient") {
                node.fill_gradients = {{.angle_degrees = 90.0F,
                    .stops = {{.position = 0.0F, .color = Color::hex(0xFA3377)},
                              {.position = 1.0F, .color = Color::hex(0x33AAFF)}}}};
            }
            if (variant == "border") {
                node.border_width = 2.0F;
                node.border_color = Color::hex(0xF07A45);
            }
            if (variant == "shadow") {
                node.box_shadows = {{.offset_x = 2.0F, .offset_y = 1.0F,
                                    .blur_radius = 3.0F, .color = Color::hex(0x000000, 0.4F)}};
            }
        }
        compare(variant, scene, 1.0F, 0U);
    }
    {
        auto scene = base;
        scene.root.clip = NodeClip{.rect = {0.5F, 0.5F, 12.0F, 5.0F}};
        compare("clip", scene, 1.0F, 0U);
    }
    {
        auto scene = base;
        scene.root.opacity = 0.6F;
        compare("opacity group", scene, 1.0F, 0U);
    }
    {
        auto scene = base;
        scene.root.isolate = true;
        compare("isolated layer", scene, 1.0F, 0U);
        compare("cached layer", scene, 1.0F, 0U, true);
    }
}

// A border lies inside its box: the pixel just outside stays background and
// the box's own edge pixel takes the border colour.
void border_inside_box() {
    Scene scene;
    scene.width = 64.0F;
    scene.height = 64.0F;
    scene.background = Color::hex(0x000000);
    scene.root = {.id = "root", .kind = SceneNode::Kind::group,
                  .bounds = {0.0F, 0.0F, scene.width, scene.height}};
    scene.root.children.push_back({
        .id = "box", .kind = SceneNode::Kind::rectangle,
        .bounds = {16.0F, 16.0F, 32.0F, 32.0F},
        .fill = Color::hex(0x0000FF),
    });
    scene.root.children[0].border_width = 4.0F;
    scene.root.children[0].border_color = Color::hex(0xFF0000);
    auto created = harness::create_gpu_surface({.width = 64U, .height = 64U, .scale = 1.0F});
    if (!created.surface) {
        expect(false, "border surface", created.status.message);
        return;
    }
    created.surface->set_layer_cache_policy({.enabled = false});
    std::string error;
    harness::CaptureResult result;
    if (!created.surface->render(scene, &error) || !capture(*created.surface, result, error)) {
        expect(false, "border render", error);
        return;
    }
    const auto at = [&](std::uint32_t x, std::uint32_t y) {
        const std::size_t offset = (static_cast<std::size_t>(y) * result.pixel_width + x) * 4U;
        return std::array<std::uint8_t, 3>{result.rgba[offset], result.rgba[offset + 1U],
                                           result.rgba[offset + 2U]};
    };
    const auto outside = at(14U, 32U);
    const auto edge = at(16U, 32U);
    const auto inner_edge = at(19U, 32U);
    const auto fill = at(20U, 32U);
    expect(outside[0] == 0U && outside[1] == 0U && outside[2] == 0U, "border stays inside box",
           "outside pixel red=" + std::to_string(outside[0]));
    expect(edge[0] == 255U && edge[2] == 0U, "border reaches box edge",
           "edge pixel red=" + std::to_string(edge[0]));
    expect(inner_edge[0] == 255U && inner_edge[2] == 0U, "border covers its full width");
    expect(fill[0] == 0U && fill[2] == 255U, "fill inside border");
}

void inset_shadow_clips_to_box() {
    auto scene = rectangles(1U);
    auto& box = scene.root.children.front();
    box.bounds = {24.0F, 24.0F, 56.0F, 56.0F};
    box.fill = Color::hex(0xFFFFFF);
    box.corner_radii = CornerRadii{8.0F, 8.0F, 8.0F, 8.0F};
    box.box_shadows = {{.offset_y = 8.0F, .blur_radius = 4.0F,
                        .color = Color::hex(0x000000), .inset = true}};
    auto created = harness::create_gpu_surface({.width = 320U, .height = 240U});
    if (!created.surface) {
        expect(false, "inset shadow surface", created.status.message);
        return;
    }
    std::string error;
    harness::CaptureResult pixels;
    if (!created.surface->render(scene, &error) || !capture(*created.surface, pixels, error)) {
        expect(false, "inset shadow render", error);
        return;
    }
    const auto red = [&](std::size_t x, std::size_t y) {
        return pixels.rgba[(y * pixels.pixel_width + x) * 4U];
    };
    expect(red(52, 26) < 24U && red(52, 52) == 255U,
           "inset shadow darkens the top edge while preserving the fill");
    expect(red(52, 81) == scene.background.red8() && red(24, 24) == scene.background.red8(),
           "inset shadow respects bounds and rounded corners");
    box.box_shadows.front().inset = false;
    if (!created.surface->render(scene, &error) || !capture(*created.surface, pixels, error)) {
        expect(false, "outset comparison render", error);
        return;
    }
    expect(red(52, 26) == 255U && red(52, 81) < scene.background.red8(),
           "switching only the inset flag updates cached paint");
}

void benchmark() {
    auto scene = rectangles(6000U);
    for (std::size_t index = 0; index < scene.root.children.size(); ++index) {
        scene.root.children[index].bounds = {
            static_cast<float>(index % 100U) * 3.0F,
            static_cast<float>(index / 100U) * 3.0F, 2.0F, 2.0F};
    }
    compare("timed scene", scene, 1.0F, 6000U);
    if (failures != 0) return;
    auto created = harness::create_gpu_surface({.width = 320U, .height = 240U});
    if (!created.surface) {
        expect(false, "benchmark surface", created.status.message);
        return;
    }
    created.surface->set_layer_cache_policy({.enabled = false});
    std::string error;
    std::vector<double> individual, batched;
    for (int round = 0; round < 14; ++round) {
        for (int path = 0; path < 2; ++path) {
            const bool enabled = (round + path) % 2 != 0;
            hooks::set_rectangle_batching(enabled);
            if (!created.surface->render(scene, &error)) {
                expect(false, "benchmark render", error);
                return;
            }
            if (round >= 2) {
                (enabled ? batched : individual).push_back(
                    created.surface->frame_stats().cpu_milliseconds);
            }
        }
    }
    std::sort(individual.begin(), individual.end());
    std::sort(batched.begin(), batched.end());
    std::cout << "TIMING 6000 rectangles: individual median_ms=" << individual[individual.size()/2]
              << " batched median_ms=" << batched[batched.size()/2] << '\n';
}

}  // namespace

int rectangle_batch_checks(bool run_benchmark) {
    RestoreBatching restore;
    const auto environment = harness::prepare_gpu_environment();
    if (!environment.ready()) return harness::report_gpu_status(environment);
    compare("dense scale 1", rectangles(), 1.0F, 600U);
    compare("dense scale 2", rectangles(), 2.0F, 600U);
    compare("dense fractional scale aligned", rectangles(), 1.5F, 600U);
    {
        auto scene = rectangles(4U);
        scene.root.children[0].bounds = {-4.0F, -2.0F, 30.0F, 20.0F};
        scene.root.children[1].bounds = {4.0F, 3.0F, 30.0F, 20.0F};
        scene.root.children[2].bounds = {4.0F, 3.0F, 30.0F, 20.0F};
        scene.root.children[3].bounds = {28.0F, 3.0F, 300.0F, 20.0F};
        compare("overlap duplicates offscreen", scene, 1.0F, 4U);
    }
    {
        auto scene = rectangles(5U);
        scene.root.children[2].fill.alpha = 0.4F;
        scene.root.children[2].bounds = {3.0F, 1.0F, 35.0F, 6.0F};
        compare("alpha barrier preserves order", scene, 1.0F, 4U);
    }
    {
        auto scene = rectangles(2U);
        for (auto& node : scene.root.children) node.bounds.x += 0.5F;
        compare("half pixels scale 1", scene, 1.0F, 0U);
        compare("half pixels scale 2", scene, 2.0F, 2U);
    }
    fallback_checks();
    border_inside_box();
    inset_shadow_clips_to_box();
    if (failures == 0 && run_benchmark) benchmark();
    return failures == 0 ? 0 : 1;
}
