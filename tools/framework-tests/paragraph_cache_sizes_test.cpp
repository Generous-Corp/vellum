// What the paragraph cache keeps: a few sizes of one text, not one per resize
// step; not every value a dragged knob showed; and nothing once the last
// editor host closes.
//
// A UI that scales its font sizes with the window draws every label at a new
// size on each live-resize step. Each size is a different layout, so the cache
// builds it; the bound is how many of those it keeps. A knob's value readout
// is a new text at each drag step, measured and painted once. The test paints labels
// through a real SkiaCanvas on a headless Dawn surface, as an editor's frame
// does. The executable exits 77 (skipped) when there is no Dawn adapter.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/canvas/bundled_fonts.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/canvas/paragraph_cache.hpp>
#include <vellum/render/headless_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <string>
#include <thread>

namespace {

namespace canvas = vellum::canvas;
using canvas::ParagraphCache;
using vellum::render::HeadlessSurface;

// Stats as SDK 0.2.15 declares it. stats() returns it by value, so a caller
// built with that header reserves this much room and reads these offsets.
struct ReleasedStats {
    std::uint64_t hits, builds, evictions, invalidations;
    std::size_t entries, protected_entries, bytes, max_entries, max_bytes;
};
#define SAME_OFFSET(field) \
    static_assert(offsetof(ParagraphCache::Stats, field) == offsetof(ReleasedStats, field))
static_assert(sizeof(ParagraphCache::Stats) == sizeof(ReleasedStats));
SAME_OFFSET(hits);
SAME_OFFSET(builds);
SAME_OFFSET(evictions);
SAME_OFFSET(invalidations);
SAME_OFFSET(entries);
SAME_OFFSET(protected_entries);
SAME_OFFSET(bytes);
SAME_OFFSET(max_entries);
SAME_OFFSET(max_bytes);
#undef SAME_OFFSET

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
    // Each build looked at the few kept sizes of its own text, not at the cache.
    CHECK(ParagraphCache::instance().size_comparisons() <= stats.builds * ParagraphCache::kMaxSizesPerText);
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


// One frame of an editor with static labels and a value readout being
// dragged: the readout is measured (to place it) and painted, as a knob does.
void paint_value_frame(HeadlessSurface& surface, const std::string& value) {
    surface.render_rgba([&value](canvas::Canvas& c) {
        c.set_font_full(kFamily, 12.0f, 400, 0, 0.0f);
        c.set_fill_color(canvas::Color::rgba8(255, 255, 255, 255));
        float y = 14.0f;
        for (const char* label : kLabels) {
            c.fill_text(label, 4.0f, y);
            y += 14.0f;
        }
        const float w = c.measure_text(value);
        c.fill_text(value, 156.0f - w, 110.0f);
    });
}

FRAMEWORK_TEST(storing_a_text_looks_only_at_its_own_sizes) {
    CHECK(register_fixture_font());
    auto surface = make_surface();
    CHECK(surface != nullptr);
    if (!surface)
        return;
    auto& cache = ParagraphCache::instance();
    cache.clear();
    cache.reset_stats();
    // Many texts, each at one size: a full cache costs a new text nothing.
    for (int value = 0; value < 300; ++value)
        paint_value_frame(*surface, std::to_string(value) + " Hz");
    CHECK(cache.stats().entries >= 300);
    CHECK(cache.size_comparisons() == 0);

    // The sizes of dropped entries are forgotten with them, whichever way they
    // went: over the limit, trimmed, or cleared.
    for (int way = 0; way < 3; ++way) {
        cache.clear();
        for (int step = 0; step < 3; ++step)
            paint_frame(*surface, 10.0f + static_cast<float>(step));
        CHECK(cache.stats().entries == kLabels.size() * 3);
        if (way == 0) {
            cache.set_limits(0, ParagraphCache::kDefaultMaxBytes);
            cache.set_limits(ParagraphCache::kDefaultMaxEntries, ParagraphCache::kDefaultMaxBytes);
        } else if (way == 1) {
            cache.trim();
        } else {
            cache.clear();
        }
        CHECK(cache.stats().entries == 0);
        cache.reset_stats();
        paint_frame(*surface, 20.0f);
        CHECK(cache.size_comparisons() == 0);
        paint_frame(*surface, 21.0f);
        CHECK(cache.size_comparisons() == kLabels.size());
    }
}

FRAMEWORK_TEST(a_dragged_value_does_not_stay_in_the_cache) {
    CHECK(register_fixture_font());
    auto surface = make_surface();
    CHECK(surface != nullptr);
    if (!surface)
        return;
    auto& cache = ParagraphCache::instance();
    cache.clear();
    // The labels have been on screen for a while: drawn, then drawn again.
    paint_value_frame(*surface, "0.0 dB");
    std::this_thread::sleep_for(ParagraphCache::kPromoteAfter + std::chrono::milliseconds(20));
    paint_value_frame(*surface, "0.0 dB");
    const auto settled = cache.stats();
    CHECK(settled.protected_entries >= kLabels.size());

    // A drag through 200 values, each shown for two frames.
    for (int step = 0; step < 200; ++step) {
        const auto value = std::to_string(-200 + step) + ".5 dB";
        paint_value_frame(*surface, value);
        paint_value_frame(*surface, value);
    }
    const auto dragging = cache.stats();
    // Control: every value was a real layout, and none was protected.
    CHECK(dragging.builds >= settled.builds + 200);
    CHECK(dragging.protected_entries == settled.protected_entries);

    // Once the readout has rested, the next value drops the old ones.
    std::this_thread::sleep_for(ParagraphCache::kProbationIdle + std::chrono::milliseconds(50));
    cache.reset_stats();
    paint_value_frame(*surface, "0.5 dB");
    const auto rested = cache.stats();
    CHECK(rested.entries <= kLabels.size() + ParagraphCache::kProbationSoftCap + 2);
    // The labels were never rebuilt.
    CHECK(rested.builds == 1);
    if (rested.entries > kLabels.size() + ParagraphCache::kProbationSoftCap + 2)
        std::fprintf(stderr, "  %zu entries after the drag rested\n", rested.entries);
}

using vellum::view::NativeViewHandle;
using vellum::view::PluginViewHost;

// The smallest editor host: no window, no surface.
class NullHost final : public PluginViewHost {
  public:
    NativeViewHandle native_handle() override { return nullptr; }
    void attach_to_parent(NativeViewHandle) override {}
    void detach() override {}
    void repaint() override {}
    void set_size(uint32_t, uint32_t) override {}
    Size get_size() const override { return {100, 100}; }
};

std::unique_ptr<PluginViewHost> make_null_host(vellum::view::View&, const PluginViewHost::Options&) {
    return std::make_unique<NullHost>();
}

struct FactoryReset {
    FactoryReset() { PluginViewHost::set_factory(make_null_host); }
    ~FactoryReset() { PluginViewHost::clear_factory(); }
};

// An editor host owned by a static object closes during static teardown, after
// the paragraph cache's first use would have started its lifetime. It is built
// before any cache access, so a function-local cache State would be destroyed
// first and its close hook would lock a destroyed mutex. The process must exit
// cleanly (run under a sanitizer or a debug mutex to see the failure).
struct StaticEditorOwner {
    vellum::view::View root;
    std::unique_ptr<PluginViewHost> host;
    StaticEditorOwner() {
        PluginViewHost::set_factory(make_null_host);
        host = PluginViewHost::create(root, PluginViewHost::Size{100, 100});
        PluginViewHost::clear_factory();
    }
    ~StaticEditorOwner() { host.reset(); }
};
StaticEditorOwner g_static_editor_owner;

FRAMEWORK_TEST(closing_an_editor_trims_the_cache_and_the_last_one_clears_it) {
    CHECK(register_fixture_font());
    auto surface = make_surface();
    CHECK(surface != nullptr);
    if (!surface)
        return;
    FactoryReset factory;
    auto& cache = ParagraphCache::instance();
    cache.clear();
    // The static owner's editor is open, so release it to make b the last one.
    g_static_editor_owner.host.reset();
    vellum::view::View root_a, root_b;
    auto a = PluginViewHost::create(root_a, PluginViewHost::Size{100, 100});
    auto b = PluginViewHost::create(root_b, PluginViewHost::Size{100, 100});
    CHECK(a != nullptr && b != nullptr);

    // Steady labels (protected) and one transient value (probation).
    paint_value_frame(*surface, "0.0 dB");
    std::this_thread::sleep_for(ParagraphCache::kPromoteAfter + std::chrono::milliseconds(20));
    paint_value_frame(*surface, "1.0 dB");
    const auto open = cache.stats();
    CHECK(open.entries > open.protected_entries); // control: probation holds something

    a.reset(); // one editor closes: only what no later frame drew goes
    const auto one_closed = cache.stats();
    CHECK(one_closed.entries == one_closed.protected_entries);
    CHECK(one_closed.protected_entries == open.protected_entries);

    b.reset(); // the last editor closes: nothing stays
    CHECK(cache.stats().entries == 0);

    // Reopen the static owner's editor so it closes at static teardown.
    g_static_editor_owner.host = PluginViewHost::create(g_static_editor_owner.root,
                                                        PluginViewHost::Size{100, 100});
    CHECK(g_static_editor_owner.host != nullptr);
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
