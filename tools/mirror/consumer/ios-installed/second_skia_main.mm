// Draws with Vellum and with another Skia, which the link must refuse. The
// linker reports a duplicate only when both copies are used.
#include "other_skia.hpp"

#include <vellum/graphics/skia_dawn_surface.hpp>

#include <string>

int main() {
    SkCanvas canvas;
    canvas.other_draw();
    std::string error;
    return vellum::graphics::SkiaDawnSurface::create({.width = 64, .height = 64, .scale = 1.0F}, &error)
        ? canvas.draws : 0;
}
