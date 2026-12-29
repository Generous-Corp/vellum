// Operations skia_surface_test.html drives on the browser surface. The page
// owns the sequence, because losing and restoring a context is asynchronous.
//
// Including the source gives the test the one step no caller can take: Skia
// abandoning its context while WebGL still works.

#include "../src/skia_surface_web.cpp"

#include <emscripten/emscripten.h>

namespace vellum::render {

struct SkiaSurfaceWebTest {
    static void abandon(SkiaSurface& surface) {
        static_cast<SkiaSurfaceWeb&>(surface).context_->releaseResourcesAndAbandonContext();
    }
};

} // namespace vellum::render

using vellum::render::SkiaSurface;

namespace {
int code(vellum::render::FrameOutcome outcome) { return static_cast<int>(outcome); }
} // namespace

extern "C" {

EMSCRIPTEN_KEEPALIVE SkiaSurface* surface_create(const char* selector, int width, int height,
                                                 float scale) {
    SkiaSurface::WebGlConfig config;
    config.canvas_selector = selector;
    config.width = static_cast<uint32_t>(width);
    config.height = static_cast<uint32_t>(height);
    config.scale_factor = scale;
    return SkiaSurface::create_webgl(config).release();
}

EMSCRIPTEN_KEEPALIVE void surface_destroy(SkiaSurface* surface) { delete surface; }

// Blue everywhere, and `red` in the logical square from (0, 0) to (4, 4).
EMSCRIPTEN_KEEPALIVE int surface_begin(SkiaSurface* surface, int red) {
    auto* canvas = surface->begin_frame();
    if (!canvas)
        return 0;
    canvas->set_fill_color(vellum::canvas::Color::rgba8(0, 0, 255));
    canvas->fill_rect(0, 0, 1000, 1000);
    canvas->set_fill_color(vellum::canvas::Color::rgba8(static_cast<uint8_t>(red), 0, 0));
    canvas->fill_rect(0, 0, 4, 4);
    return 1;
}

// Overlapping dots at centers that no float holds exactly.
EMSCRIPTEN_KEEPALIVE int surface_dots(SkiaSurface* surface, int count) {
    auto* canvas = surface->begin_frame();
    if (!canvas)
        return -1;
    for (int i = 0; i < count; ++i) {
        const float along = static_cast<float>(i) / static_cast<float>(count);
        canvas->set_fill_color(vellum::canvas::Color::rgba8(static_cast<uint8_t>(i), 0, 0));
        canvas->fill_circle(10.1f + 1180.0f * along, 10.3f + 680.0f * along, 1.55f);
    }
    return code(surface->end_frame());
}

// Red shapes on blue: a rounded rectangle, a frame, and a square that is moved
// and then clipped to its left half.
EMSCRIPTEN_KEEPALIVE int surface_shapes(SkiaSurface* surface) {
    auto* canvas = surface->begin_frame();
    if (!canvas)
        return -1;
    const auto red = vellum::canvas::Color::rgba8(200, 0, 0);
    canvas->set_fill_color(vellum::canvas::Color::rgba8(0, 0, 255));
    canvas->fill_rect(0, 0, 1000, 1000);
    canvas->set_fill_color(red);
    canvas->fill_rounded_rect(0, 0, 20, 20, 8);
    canvas->set_stroke_color(red);
    canvas->set_line_width(4);
    canvas->stroke_rect(26, 2, 16, 16);
    canvas->save();
    canvas->translate(48, 0);
    canvas->clip_rect(0, 0, 10, 20);
    canvas->fill_rect(0, 0, 20, 20);
    canvas->restore();
    return code(surface->end_frame());
}

EMSCRIPTEN_KEEPALIVE int surface_end(SkiaSurface* surface) { return code(surface->end_frame()); }
EMSCRIPTEN_KEEPALIVE int surface_outcome(SkiaSurface* surface) {
    return code(surface->last_frame_outcome());
}
EMSCRIPTEN_KEEPALIVE int surface_available(SkiaSurface* surface) { return surface->is_available(); }
EMSCRIPTEN_KEEPALIVE void surface_abandon(SkiaSurface* surface) {
    vellum::render::SkiaSurfaceWebTest::abandon(*surface);
}
EMSCRIPTEN_KEEPALIVE void surface_resize(SkiaSurface* surface, int width, int height, float scale) {
    surface->resize(static_cast<uint32_t>(width), static_cast<uint32_t>(height), scale);
}

// The red channel at a device pixel, or -1 when there is no frame to read.
EMSCRIPTEN_KEEPALIVE int surface_read_red(SkiaSurface* surface, int x, int y) {
    std::vector<uint8_t> pixels;
    uint32_t width = 0, height = 0;
    if (!surface->read_current_rgba(pixels, width, height))
        return -1;
    return pixels.at((static_cast<size_t>(y) * width + static_cast<size_t>(x)) * 4);
}
}
