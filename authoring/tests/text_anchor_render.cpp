// Renders one retained tree with Skia Graphite and writes its pixels, for
// run_text_anchor_browser.py. Output: width and height as two text lines, then
// RGBA8 rows.
#include "rendered_tree_materializer.hpp"

#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>

#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

int main(int argc, char** argv) {
    if (argc != 3) {
        std::cerr << "usage: vellum-text-anchor-render <tree.json> <out.rgba>\n";
        return 2;
    }
    std::ifstream input(argv[1], std::ios::binary);
    std::ostringstream json;
    json << input.rdbuf();
    std::string error;
    vellum::authoring::RenderedApplication rendered;
    if (!input || !vellum::authoring::materialize_rendered_tree(json.str(), rendered, &error) ||
        !vellum::app_host::register_native_dawn_bootstrap(&error)) {
        std::cerr << error << '\n';
        return 1;
    }
    auto surface = vellum::graphics::SkiaDawnSurface::create(
        {.width = static_cast<std::uint32_t>(rendered.scene.width),
         .height = static_cast<std::uint32_t>(rendered.scene.height),
         .scale = 2.0F},
        &error);
    std::vector<std::uint8_t> rgba;
    std::uint32_t width = 0;
    std::uint32_t height = 0;
    if (!surface || !surface->render(rendered.scene, &error) ||
        !surface->capture_rgba(rgba, width, height, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    std::ofstream output(argv[2], std::ios::binary | std::ios::trunc);
    output << width << '\n' << height << '\n';
    output.write(reinterpret_cast<const char*>(rgba.data()),
                 static_cast<std::streamsize>(rgba.size()));
    return output ? 0 : 1;
}
