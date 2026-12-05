// The paragraph cache keeps a few sizes of one text, not one per resize step.
//
// A UI that scales its font sizes with the window draws every label at a new
// size on each live-resize step. Each size is a different layout, so the cache
// builds it; the bound is how many of those it keeps. The test paints labels
// through a real SkiaCanvas on a headless Dawn surface, as an editor's frame
// does. The executable exits 77 (skipped) when there is no Dawn adapter.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/canvas/bundled_fonts.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/canvas/paragraph_cache.hpp>
#include <vellum/render/headless_surface.hpp>

#include <array>
#include <string>

namespace {

namespace canvas = vellum::canvas;
using canvas::ParagraphCache;
using vellum::render::HeadlessSurface;

constexpr const char* kFamily = "Paragraph Cache Sizes Mono";
constexpr std::array<const char*, 4> kLabels{"Input", "Output", "Noise Gate", "-80.0 dB"};

bool register_fixture_font() {
    static const bool registered = canvas::register_font_file(VELLUM_TEST_FONT_PATH, kFamily);
    return registered;
}

std::unique_ptr<HeadlessSurface> make_surface() {
    HeadlessSurface::Config cfg;
    cfg.width = 160;
    cfg.height = 120;
    cfg.scale_factor = 1.0f;
    std::string err;
    return HeadlessSurface::create(cfg, &err);
}

// One frame of the scaled UI: every label at @p size.
void paint_frame(HeadlessSurface& surface, float size) {
    surface.render_rgba([size](canvas::Canvas& c) {
        c.set_font_full(kFamily, size, 400, 0, 0.0f);
        c.set_fill_color(canvas::Color::rgba8(255, 255, 255, 255));
        float y = size;
        for (const char* label : kLabels) {
            c.fill_text(label, 4.0f, y);
            y += size * 1.2f;
        }
    });
}

FRAMEWORK_TEST(a_live_resize_keeps_a_few_sizes_per_label) {
    CHECK(register_fixture_font());
    auto surface = make_surface();
    CHECK(surface != nullptr);
    if (!surface)
        return;
    auto& cache = ParagraphCache::instance();
    cache.clear();
    cache.reset_stats();

    // 22 resize steps, each a new size and two frames at it.
    for (int step = 0; step < 22; ++step) {
        const float size = 10.0f + 0.5f * static_cast<float>(step);
        paint_frame(*surface, size);
        paint_frame(*surface, size);
    }
    const auto stats = cache.stats();
    // Every size was a real layout: a build per label per step.
    CHECK(stats.builds >= kLabels.size() * 22);
    // Control: the second frame at each size was served from the cache.
    CHECK(stats.hits >= kLabels.size() * 22);
    CHECK(stats.entries <= kLabels.size() * ParagraphCache::kMaxSizesPerText);
    CHECK(stats.entries >= kLabels.size());
    if (stats.entries > kLabels.size() * ParagraphCache::kMaxSizesPerText)
        std::fprintf(stderr, "  %zu entries after 22 steps\n", stats.entries);
}

FRAMEWORK_TEST(the_size_a_resize_returns_to_is_still_cached) {
    CHECK(register_fixture_font());
    auto surface = make_surface();
    CHECK(surface != nullptr);
    if (!surface)
        return;
    auto& cache = ParagraphCache::instance();
    cache.clear();
    // Up one step and back: both sizes stay, so returning builds nothing.
    paint_frame(*surface, 12.0f);
    paint_frame(*surface, 13.0f);
    cache.reset_stats();
    paint_frame(*surface, 12.0f);
    CHECK(cache.stats().builds == 0);
    CHECK(cache.stats().hits == kLabels.size());
}

FRAMEWORK_TEST(two_sizes_painted_in_each_frame_both_stay) {
    CHECK(register_fixture_font());
    auto surface = make_surface();
    CHECK(surface != nullptr);
    if (!surface)
        return;
    auto& cache = ParagraphCache::instance();
    cache.clear();
    // A title and a caption share text at two sizes, and a third resize-driven
    // size churns beside them: the two steady sizes are never the ones dropped.
    for (int step = 0; step < 12; ++step) {
        surface->render_rgba([step](canvas::Canvas& c) {
            c.set_fill_color(canvas::Color::rgba8(255, 255, 255, 255));
            c.set_font_full(kFamily, 18.0f, 400, 0, 0.0f);
            c.fill_text("Output", 4.0f, 20.0f);
            c.set_font_full(kFamily, 9.0f, 400, 0, 0.0f);
            c.fill_text("Output", 4.0f, 40.0f);
            c.set_font_full(kFamily, 11.0f + static_cast<float>(step), 400, 0, 0.0f);
            c.fill_text("Output", 4.0f, 60.0f);
        });
    }
    cache.reset_stats();
    surface->render_rgba([](canvas::Canvas& c) {
        c.set_font_full(kFamily, 18.0f, 400, 0, 0.0f);
        c.fill_text("Output", 4.0f, 20.0f);
        c.set_font_full(kFamily, 9.0f, 400, 0, 0.0f);
        c.fill_text("Output", 4.0f, 40.0f);
    });
    CHECK(cache.stats().builds == 0);
    CHECK(cache.stats().entries <= ParagraphCache::kMaxSizesPerText);
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    if (!make_surface())
        return framework_test::gpu_unavailable("no headless GPU surface");
    return framework_test::run_all();
}
