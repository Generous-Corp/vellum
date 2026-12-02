// vellum-gpu-adapter-probe: renders a fixed two-card scene offscreen on the
// SDK's GPU runtime, reads it back, and prints one `pulp.gpu-adapter-probe.v1`
// JSON line for `vellum diagnose-gpu`. It opens no window.
//
//   --simulate-empty-adapter  forget the adapter name before judging, the
//                             negative control that must never pass

#include "adapter_probe.hpp"

#include <vellum/graphics/color.hpp>
#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/graphics/scene.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>

#include <cstring>
#include <iostream>
#include <string>

namespace {

namespace graphics = vellum::graphics;
namespace probe = vellum::gpu_probe;

graphics::SceneNode card(const char* id, float x, std::uint32_t rgb) {
    graphics::SceneNode node;
    node.id = id;
    node.kind = graphics::SceneNode::Kind::rectangle;
    node.bounds = {x, 10.0F, 40.0F, 40.0F};
    node.fill = graphics::Color::hex(rgb);
    return node;
}

graphics::Scene probe_scene() {
    graphics::Scene scene;
    scene.width = static_cast<float>(probe::kSceneWidth);
    scene.height = static_cast<float>(probe::kSceneHeight);
    scene.background = graphics::Color::hex(probe::kBackground);
    scene.root.id = "probe";
    scene.root.kind = graphics::SceneNode::Kind::group;
    scene.root.bounds = {0.0F, 0.0F, scene.width, scene.height};
    scene.root.children = {card("probe/left", 10.0F, probe::kLeftCard),
                           card("probe/right", 70.0F, probe::kRightCard)};
    return scene;
}

}  // namespace

int main(int argc, char** argv) {
    bool simulate_empty_adapter = false;
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--simulate-empty-adapter") == 0) {
            simulate_empty_adapter = true;
        } else {
            std::cerr << "usage: vellum-gpu-adapter-probe [--simulate-empty-adapter]\n";
            return 64;
        }
    }

    graphics::GpuEvidence evidence;
    probe::Frame frame;
    bool captured = false;
    std::string error;
    if (vellum::app_host::register_native_dawn_bootstrap(&error)) {
        auto surface = graphics::SkiaDawnSurface::create(
            {.width = probe::kSceneWidth, .height = probe::kSceneHeight, .scale = 1.0F}, &error);
        if (surface) {
            evidence = surface->evidence();
            if (evidence.available && surface->render(probe_scene(), &error)) {
                captured = surface->capture_rgba(frame.rgba, frame.width, frame.height, &error);
            }
        }
    }
    if (simulate_empty_adapter) evidence.adapter.clear();

    const auto report = probe::classify(evidence, captured ? &frame : nullptr);
    std::cout << probe::to_json(report) << '\n';
    if (report.verdict != probe::Verdict::pass && !error.empty()) {
        std::cerr << "vellum-gpu-adapter-probe: " << error << '\n';
    }
    return probe::exit_code(report.verdict);
}
