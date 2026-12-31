// SkiaSurface on a real Dawn device: the frame cycle, retained layers, the
// persistent-scene blit, readback and its failure paths, and the retained
// layer stores of SkiaCanvas. Every case that needs pixels reads them back
// from the GPU. Offscreen only; no window is created. The executable exits 77
// (skipped) when there is no Dawn adapter or the adapter is the Null backend,
// which cannot produce raster output.

#include "skia_surface_test_support.hpp"
#include "ios_frame_request.hpp"

#include "include/core/SkMilestone.h"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/canvas/skia_canvas.hpp>
#include <vellum/render/gpu_diagnostics.hpp>
#include <vellum/render/gpu_start.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/skia_surface.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <thread>
#include <vector>


namespace {

using skia_surface_test::TextureDrawableGpu;
using skia_surface_test::make_drawable_texture;
#if !defined(_WIN32)
using skia_surface_test::StderrCapture;
#endif
using skia_surface_test::pixel_is;
using skia_surface_test::read_drawable;
using vellum::render::GpuSurface;
using vellum::render::SkiaSurface;

FRAMEWORK_TEST(frame_settlement_keeps_damage_for_every_non_output_outcome) {
    using vellum::render::FrameOutcome;
    using vellum::render::settle_frame;
    for (const auto outcome : {FrameOutcome::presented, FrameOutcome::offscreen}) {
        CHECK(settle_frame(outcome).retire_damage);
        CHECK_FALSE(settle_frame(outcome).request_repaint);
    }
    // A retryable submission failure is retried exactly like a lost drawable.
    for (const auto outcome : {FrameOutcome::recreate, FrameOutcome::failed}) {
        CHECK_FALSE(settle_frame(outcome).retire_damage);
        CHECK(settle_frame(outcome).request_repaint);
    }
}

FRAMEWORK_TEST(editor_retry_waits_and_stops_after_failed_attempts) {
    using vellum::render::FrameRetry;
    using vellum::render::FrameOutcome;
    FrameRetry retry;
    auto now = FrameRetry::Clock::time_point{};
    for (unsigned attempt = 0; attempt < FrameRetry::limit; ++attempt) {
        retry.finish(FrameOutcome::recreate, now);
        REQUIRE(retry.pending());
        CHECK_FALSE(retry.take_due(now + std::chrono::milliseconds(250)));
        now += FrameRetry::delay;
        REQUIRE(retry.take_due(now));
        CHECK_FALSE(retry.take_due(now));
    }
    retry.finish(FrameOutcome::recreate, now);
    CHECK_FALSE(retry.pending());
    // A failed retry does not reset the attempt budget.
    retry.finish(FrameOutcome::failed, now);
    retry.finish(FrameOutcome::recreate, now);
    CHECK_FALSE(retry.pending());
    retry.finish(FrameOutcome::presented, now);
    retry.finish(FrameOutcome::recreate, now);
    CHECK(retry.pending());
    retry.cancel();
    CHECK_FALSE(retry.take_due(now + FrameRetry::delay));
    // A retryable submission failure schedules a bounded retry, like a lost drawable.
    retry.finish(FrameOutcome::failed, now);
    CHECK(retry.pending());
}

FRAMEWORK_TEST(ios_ticks_stop_drawing_a_frame_that_always_fails) {
    using namespace std::chrono_literals;
    using vellum::render::FrameOutcome;
    using vellum::render::FrameRetry;
    std::atomic<bool> requested{true};
    FrameRetry retry;
    auto now = FrameRetry::Clock::time_point{};
    const auto draws_in = [&](int ticks, FrameOutcome outcome) {
        unsigned draws = 0;
        for (; ticks > 0; --ticks, now += 16ms) {
            if (!vellum::view::take_frame_request(requested, retry, now)) continue;
            ++draws;
            vellum::view::settle_retry(retry, outcome, now);
        }
        return draws;
    };
    // Ten seconds of ticks: the first attempt and its retries, not 625 draws.
    CHECK(draws_in(625, FrameOutcome::failed) == 1 + FrameRetry::limit);
    // A new request still draws, at once and once.
    requested = true;
    CHECK(draws_in(1, FrameOutcome::presented) == 1);
    CHECK(draws_in(625, FrameOutcome::presented) == 0);
    // A request made while a retry waits does not wait with it, and a frame
    // that reaches the screen cancels that retry.
    requested = true;
    CHECK(draws_in(1, FrameOutcome::recreate) == 1);
    CHECK(retry.pending());
    requested = true;
    CHECK(draws_in(1, FrameOutcome::presented) == 1);
    CHECK(draws_in(625, FrameOutcome::presented) == 0);
}

FRAMEWORK_TEST(ios_ticks_retry_again_after_a_resize) {
    using namespace std::chrono_literals;
    using vellum::render::FrameOutcome;
    using vellum::render::FrameRetry;
    std::atomic<bool> requested{true};
    FrameRetry retry;
    auto now = FrameRetry::Clock::time_point{};
    const auto run = [&](auto outcome_of) {
        unsigned draws = 0;
        for (int tick = 0; tick < 625; ++tick, now += 16ms)
            if (vellum::view::take_frame_request(requested, retry, now))
                vellum::view::settle_retry(retry, outcome_of(++draws), now);
        return draws;
    };
    // Use up every retry, then resize. One more rejected frame must still be
    // followed by a frame that is drawn.
    CHECK(run([](unsigned) { return FrameOutcome::failed; }) == 1 + FrameRetry::limit);
    vellum::view::restart_frames(requested, retry);
    CHECK(run([](unsigned draw) {
        return draw == 1 ? FrameOutcome::failed : FrameOutcome::presented;
    }) == 2);
}

FRAMEWORK_TEST(gpu_start_is_tried_again_a_few_times) {
    using namespace std::chrono_literals;
    using vellum::render::FrameRetry;
    auto now = FrameRetry::Clock::time_point{};
    // Ten seconds of ticks after a first start at creation. Returns every start.
    const auto starts_in = [&](vellum::render::GpuStart& gpu, auto succeeds) {
        unsigned starts = 0;
        for (int tick = 0; tick < 625; ++tick, now += 16ms)
            if (gpu.take_due(now)) gpu.attempt(now, [&] { return succeeds(++starts); });
        return starts;
    };
    // One failure: the next start succeeds, and is the last one.
    vellum::render::GpuStart once;
    CHECK(!once.attempt(now, [] { return false; }));
    CHECK(!once.take_due(now));
    CHECK(starts_in(once, [](unsigned) { return true; }) == 1);
    // A GPU that never starts is not tried on every tick.
    vellum::render::GpuStart never;
    CHECK(!never.attempt(now, [] { return false; }));
    CHECK(starts_in(never, [](unsigned) { return false; }) == FrameRetry::limit);
    // Becoming active allows more tries, and one of them may succeed.
    never.allow_retries(now);
    CHECK(starts_in(never, [](unsigned start) { return start == 2; }) == 2);
    // A start that succeeds at once is not repeated.
    vellum::render::GpuStart healthy;
    CHECK(healthy.attempt(now, [] { return true; }));
    CHECK(starts_in(healthy, [](unsigned) { return true; }) == 0);
}

FRAMEWORK_TEST(ios_ticks_keep_trying_while_the_gpu_is_gone) {
    using namespace std::chrono_literals;
    using vellum::render::FrameOutcome;
    using vellum::render::FrameRetry;
    std::atomic<bool> requested{true};
    FrameRetry retry;
    auto now = FrameRetry::Clock::time_point{};
    unsigned draws = 0;
    // An idle view whose GPU comes back at the 20th try, about six seconds later.
    for (int tick = 0; tick < 1250; ++tick, now += 16ms)
        if (vellum::view::take_frame_request(requested, retry, now))
            vellum::view::settle_retry(
                retry, ++draws < 20 ? FrameOutcome::recreate : FrameOutcome::presented, now);
    CHECK(draws == 20);
    CHECK_FALSE(retry.pending());
}

FRAMEWORK_TEST(creation_needs_an_initialized_gpu_surface) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(!(!gpu));

    // Don't initialize GpuSurface: SkiaSurface should fail gracefully
    SkiaSurface::Config config{};
    config.width = 400;
    config.height = 300;

    auto skia = SkiaSurface::create(*gpu, config);
    // Should be null because GpuSurface has no Dawn handles
    REQUIRE(skia == nullptr);
}

FRAMEWORK_TEST(creation_shares_the_gpu_surface_device) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(!(!gpu));

    GpuSurface::Config gpu_config{};
    gpu_config.width = 400;
    gpu_config.height = 300;

    REQUIRE(!(!gpu->initialize(gpu_config)));

    SkiaSurface::Config config{};
    config.width = 400;
    config.height = 300;
    config.scale_factor = 1.0f;

    auto skia = SkiaSurface::create(*gpu, config);
    REQUIRE(!(!skia));

    REQUIRE(skia->is_available());
}

FRAMEWORK_TEST(an_offscreen_frame_cycle_draws_and_submits) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(!(!gpu));

    GpuSurface::Config gpu_config{};
    gpu_config.width = 200;
    gpu_config.height = 150;

    REQUIRE(!(!gpu->initialize(gpu_config)));

    SkiaSurface::Config config{};
    config.width = 200;
    config.height = 150;

    auto skia = SkiaSurface::create(*gpu, config);
    REQUIRE(!(!skia || !skia->is_available()));

    // Frame cycle: GpuSurface brackets the frame, SkiaSurface draws
    REQUIRE(gpu->begin_frame());

    auto* canvas = skia->begin_frame();
    REQUIRE(canvas != nullptr);

    // Draw something
    canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
    canvas->fill_rect(0, 0, 200, 150);

    skia->end_frame();  // submit Graphite recording
    gpu->end_frame();   // present (no-op in offscreen mode)
}

FRAMEWORK_TEST(repeated_frame_cycles_keep_no_state) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(!(!gpu));

    GpuSurface::Config gpu_config{};
    gpu_config.width = 100;
    gpu_config.height = 100;

    REQUIRE(!(!gpu->initialize(gpu_config)));

    auto skia = SkiaSurface::create(*gpu, {.width = 100, .height = 100});
    REQUIRE(!(!skia || !skia->is_available()));

    // Multiple frames: verify no state leaks
    for (int i = 0; i < 5; ++i) {
        REQUIRE(gpu->begin_frame());
        auto* canvas = skia->begin_frame();
        REQUIRE(canvas != nullptr);
        canvas->fill_rect(0, 0, 100, 100);
        skia->end_frame();
        gpu->end_frame();
    }
}

FRAMEWORK_TEST(cacheable_layers_survive_across_frame_canvases) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(!(!gpu));

    GpuSurface::Config gpu_config{};
    gpu_config.width = 100;
    gpu_config.height = 100;
    REQUIRE(!(!gpu->initialize(gpu_config)));
    REQUIRE(!(gpu->adapter_info().backend_type == "Null"));

    auto skia = SkiaSurface::create(*gpu, {.width = 100, .height = 100});
    REQUIRE(!(!skia || !skia->is_available()));

    REQUIRE(gpu->begin_frame());
    auto* first_frame = skia->begin_frame();
    REQUIRE(first_frame != nullptr);
    REQUIRE(first_frame->supports(
        vellum::canvas::CanvasCapability::retained_layer_cache));

    first_frame->begin_layer({0.0f, 0.0f, 100.0f, 100.0f},
                             /*cacheable=*/true);
    first_frame->set_fill_color(
        vellum::canvas::Color::rgba8(255, 0, 0));
    first_frame->fill_rect(0.0f, 0.0f, 100.0f, 100.0f);
    const auto cached = first_frame->end_layer();
    REQUIRE(cached);
    REQUIRE(first_frame->layer_valid(cached));
    first_frame->draw_layer(cached);

    skia->end_frame();
    gpu->end_frame();

    REQUIRE(gpu->begin_frame());
    auto* second_frame = skia->begin_frame();
    REQUIRE(second_frame != nullptr);

    // SkiaSurface wraps each frame in a fresh SkiaCanvas. The renderer-owned
    // retained-layer store must keep both the handle and its SkImage alive.
    REQUIRE(second_frame->layer_valid(cached));
    second_frame->set_fill_color(
        vellum::canvas::Color::rgba8(0, 0, 255));
    second_frame->fill_rect(0.0f, 0.0f, 100.0f, 100.0f);
    second_frame->draw_layer(cached);

    std::vector<uint8_t> pixels;
    uint32_t pixel_width = 0;
    uint32_t pixel_height = 0;
    REQUIRE(skia->read_current_rgba(
        pixels, pixel_width, pixel_height));
    REQUIRE(pixel_width == 100);
    REQUIRE(pixel_height == 100);
    const size_t center =
        (static_cast<size_t>(50) * pixel_width + 50u) * 4u;
    REQUIRE(pixels.at(center) > 200);
    REQUIRE(pixels.at(center + 1) < 50);
    REQUIRE(pixels.at(center + 2) < 50);

    skia->end_frame();
    gpu->end_frame();

    // Moving the renderer to a new DPI retires the old-density texture.
    skia->resize(100, 100, 2.0f);
    REQUIRE(gpu->begin_frame());
    auto* scaled_frame = skia->begin_frame();
    REQUIRE(scaled_frame != nullptr);
    REQUIRE_FALSE(scaled_frame->layer_valid(cached));
    skia->end_frame();
    gpu->end_frame();
}

FRAMEWORK_TEST(readback_fails_when_graphite_rejects_the_flushed_recording) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(!(!gpu));

    GpuSurface::Config gpu_config{};
    gpu_config.width = 64;
    gpu_config.height = 64;
    REQUIRE(!(!gpu->initialize(gpu_config)));
    REQUIRE(!(gpu->adapter_info().backend_type == "Null"));

    auto skia = SkiaSurface::create(*gpu, {.width = 64, .height = 64});
    REQUIRE(!(!skia || !skia->is_available()));

    // Restores the production path even when an assertion below throws.
    struct HookGuard {
        explicit HookGuard(SkiaSurface::InsertOutcomeHook hook) {
            SkiaSurface::set_insert_outcome_hook_for_testing(hook);
        }
        ~HookGuard() {
            SkiaSurface::set_insert_outcome_hook_for_testing(nullptr);
        }
    };

    auto draw_red_frame = [&]() {
        REQUIRE(gpu->begin_frame());
        auto* canvas = skia->begin_frame();
        REQUIRE(canvas != nullptr);
        canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
        canvas->fill_rect(0.0f, 0.0f, 64.0f, 64.0f);
    };

    std::vector<uint8_t> pixels;
    uint32_t pixel_width = 0;
    uint32_t pixel_height = 0;

    // Control: an accepted flush captures the frame and the frame succeeds.
    draw_red_frame();
    REQUIRE(skia->read_current_rgba(pixels, pixel_width, pixel_height));
    REQUIRE(pixels.at((32u * pixel_width + 32u) * 4u) > 200);
    REQUIRE(skia->end_frame() == vellum::render::FrameOutcome::offscreen);
    REQUIRE(skia->wait_for_submitted_work());
    gpu->end_frame();

    // A rejected flush is a failed capture, and the frame it belonged to is a
    // failed frame rather than one whose work "already reached the GPU".
    {
        HookGuard reject([](bool) { return false; });
        draw_red_frame();
        REQUIRE_FALSE(skia->read_current_rgba(pixels, pixel_width, pixel_height));
        REQUIRE(skia->end_frame() == vellum::render::FrameOutcome::failed);
        gpu->end_frame();
    }

    // Removing the hook restores normal captures on the same surface.
    draw_red_frame();
    REQUIRE(skia->read_current_rgba(pixels, pixel_width, pixel_height));
    REQUIRE(skia->end_frame() == vellum::render::FrameOutcome::offscreen);
    gpu->end_frame();
}

#if SK_MILESTONE >= 160
// Dawn drops the work that raised a validation error, so a frame that raises
// one while it is submitted, or while a capture flushes it, did not draw.
FRAMEWORK_TEST(a_frame_whose_submission_dawn_rejects_is_failed_and_the_device_is_kept) {
    using vellum::render::FrameOutcome;
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(gpu && gpu->initialize({.width = 64, .height = 64}));
    auto skia = SkiaSurface::create(*gpu, {.width = 64, .height = 64});
    REQUIRE(skia && skia->is_available());
    const auto device = *static_cast<wgpu::Device*>(gpu->dawn_device_handle());

    // Writes past the end of a buffer, which Dawn refuses.
    static wgpu::Queue queue;
    static wgpu::Buffer buffer;
    struct Rejection {
        explicit Rejection(const wgpu::Device& device) {
            wgpu::BufferDescriptor small{};
            small.size = 4;
            small.usage = wgpu::BufferUsage::CopyDst;
            buffer = device.CreateBuffer(&small);
            queue = device.GetQueue();
            SkiaSurface::set_insert_outcome_hook_for_testing(write_past_end);
        }
        static bool write_past_end(bool accepted) {
            const std::uint32_t value = 0;
            queue.WriteBuffer(buffer, 64, &value, sizeof(value));
            return accepted;
        }
        ~Rejection() {
            SkiaSurface::set_insert_outcome_hook_for_testing(nullptr);
            buffer = nullptr;
            queue = nullptr;
        }
    };
    const auto draw = [&] {
        REQUIRE(gpu->begin_frame());
        auto* canvas = skia->begin_frame();
        REQUIRE(canvas != nullptr);
        canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
        canvas->fill_rect(0, 0, 64, 64);
    };
    std::vector<std::uint8_t> pixels;
    std::uint32_t width = 0, height = 0;

    draw();
    CHECK(skia->end_frame() == FrameOutcome::offscreen);
    gpu->end_frame();
    {
        Rejection rejection(device);
        draw();
        CHECK(skia->end_frame() == FrameOutcome::failed);
        CHECK(skia->last_frame_outcome() == FrameOutcome::failed);
        CHECK_FALSE(skia->read_current_rgba(pixels, width, height));
        gpu->end_frame();

        draw();
        CHECK_FALSE(skia->read_current_rgba(pixels, width, height));
        CHECK(skia->end_frame() == FrameOutcome::failed);
        gpu->end_frame();
    }
    draw();
    REQUIRE(skia->read_current_rgba(pixels, width, height));
    CHECK(pixel_is(pixels, width, 32, 32, 255, 0, 0));
    CHECK(skia->end_frame() == FrameOutcome::offscreen);
    gpu->end_frame();
    CHECK(static_cast<wgpu::Device*>(gpu->dawn_device_handle())->Get() == device.Get());
}

// A surface that is not Dawn's own has no way to give a drawable back, but it must
// not present the drawable of a frame that failed.
FRAMEWORK_TEST(a_failed_frame_is_not_presented_on_another_kind_of_surface) {
    using vellum::render::FrameOutcome;
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(gpu && gpu->initialize({.width = 64, .height = 64}));
    TextureDrawableGpu other(*gpu);
    auto drawable = make_drawable_texture(*gpu, 64, 64);
    other.set_drawable(&drawable);
    auto skia = SkiaSurface::create(other, {.width = 64, .height = 64});
    REQUIRE(skia && skia->is_available());

    CHECK(skia->present_frame(other, FrameOutcome::failed) == FrameOutcome::failed);
    CHECK(other.presents == 0);
    CHECK(skia->present_frame(other, FrameOutcome::presented) == FrameOutcome::presented);
    CHECK(other.presents == 1);
}

// Dawn drops the uploads of a rejected submission too. What the frame drew for the
// first time must be uploaded again, or every later frame lacks it.
void next_frame_is_complete_after_a_dropped_one(bool read_during_the_frame) {
    using vellum::render::FrameOutcome;
    // An 8 x 8 green PNG.
    static const std::uint8_t png[] = {
        0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00, 0x00, 0x00, 0x0d, 0x49, 0x48,
        0x44, 0x52, 0x00, 0x00, 0x00, 0x08, 0x00, 0x00, 0x00, 0x08, 0x08, 0x02, 0x00, 0x00,
        0x00, 0x4b, 0x6d, 0x29, 0xdc, 0x00, 0x00, 0x00, 0x10, 0x49, 0x44, 0x41, 0x54, 0x78,
        0xda, 0x63, 0x60, 0xf8, 0xcf, 0x80, 0x1d, 0x0d, 0x2d, 0x09, 0x00, 0xe9, 0x30, 0x3f,
        0xc1, 0x1d, 0x81, 0xdc, 0x01, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4e, 0x44, 0xae,
        0x42, 0x60, 0x82};
    // An image drawn from a file keeps its texture for later frames.
    const auto file = std::filesystem::temp_directory_path() /
                      (std::string("vellum-dropped-frame-") + (read_during_the_frame ? "read" : "end") + ".png");
    std::ofstream(file, std::ios::binary).write(reinterpret_cast<const char*>(png), sizeof(png));
    const auto draw = [&](GpuSurface& gpu, SkiaSurface& skia) {
        REQUIRE(gpu.begin_frame());
        auto* canvas = dynamic_cast<vellum::canvas::SkiaCanvas*>(skia.begin_frame());
        REQUIRE(canvas != nullptr);
        canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
        canvas->fill_rect(0, 0, 128, 64);
        CHECK(canvas->draw_image_from_file(file.string(), 0, 0, 32, 32));
        canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 255, 255));
        canvas->set_font("sans-serif", 20);
        canvas->fill_text("Vellum", 40, 40);
        return canvas;
    };
    std::vector<std::uint8_t> expected, pixels;
    std::uint32_t width = 0, height = 0;
    const auto fresh = GpuSurface::create_dawn(), gpu = GpuSurface::create_dawn();
    REQUIRE(fresh && fresh->initialize({.width = 128, .height = 64}));
    REQUIRE(gpu && gpu->initialize({.width = 128, .height = 64}));
    const auto reference = SkiaSurface::create(*fresh, {.width = 128, .height = 64});
    const auto skia = SkiaSurface::create(*gpu, {.width = 128, .height = 64});
    REQUIRE(reference && reference->is_available() && skia && skia->is_available());
    draw(*fresh, *reference);
    REQUIRE(reference->read_current_rgba(expected, width, height));
    CHECK(pixel_is(expected, width, 16, 16, 0, 255, 0));

    auto* canvas = draw(*gpu, *skia);
    canvas->begin_layer({96, 0, 32, 32}, /*cacheable=*/true);
    canvas->fill_rect(96, 0, 32, 32);
    const auto layer = canvas->end_layer();
    REQUIRE(canvas->layer_valid(layer));
    canvas->draw_layer(layer);
    // Dawn refuses a submission that uses a destroyed texture.
    auto texture = make_drawable_texture(*gpu, 8, 8);
    REQUIRE(canvas->draw_native_dawn_texture(&texture, 8, 8, "rgba8unorm", 64, 0, 8, 8));
    texture.Destroy();
    if (read_during_the_frame) CHECK_FALSE(skia->read_current_rgba(pixels, width, height));
    CHECK(skia->end_frame() == FrameOutcome::failed);
    gpu->end_frame();

    canvas = draw(*gpu, *skia);
    CHECK_FALSE(canvas->layer_valid(layer));
    REQUIRE(skia->read_current_rgba(pixels, width, height));
    CHECK(pixel_is(pixels, width, 16, 16, 0, 255, 0));
    REQUIRE(pixels.size() == expected.size());
    std::size_t text = 0, wrong = 0;
    for (std::size_t i = 0; i < expected.size(); i += 4) {
        text += expected[i] > 200 && expected[i + 2] > 200;
        wrong += !std::equal(&expected[i], &expected[i] + 4, &pixels[i]);
    }
    std::printf("after a dropped frame: %zu text pixel(s), %zu wrong pixel(s)\n", text, wrong);
    CHECK(wrong == 0);
    CHECK(skia->end_frame() == FrameOutcome::offscreen);
    gpu->end_frame();
    std::filesystem::remove(file);
}

FRAMEWORK_TEST(the_frame_after_a_dropped_submission_uploads_everything_again) {
    next_frame_is_complete_after_a_dropped_one(false);
}

FRAMEWORK_TEST(the_frame_after_a_dropped_readback_flush_uploads_everything_again) {
    next_frame_is_complete_after_a_dropped_one(true);
}

// The rule above needs Dawn to report during the call that raised the error.
FRAMEWORK_TEST(dawn_reports_a_validation_error_before_the_call_returns) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(gpu && gpu->initialize({.width = 16, .height = 16}));
    const auto device = *static_cast<wgpu::Device*>(gpu->dawn_device_handle());
    wgpu::BufferDescriptor small{};
    small.size = 4;
    small.usage = wgpu::BufferUsage::CopyDst;
    const auto buffer = device.CreateBuffer(&small);
    const auto before = vellum::render::gpu_diagnostics_stats().emitted;
    const std::uint32_t value = 0;
    device.GetQueue().WriteBuffer(buffer, 64, &value, sizeof(value));
    CHECK(vellum::render::gpu_diagnostics_stats().emitted == before + 1);
}
#endif

FRAMEWORK_TEST(the_persistent_scene_blit_presents_each_frames_own_scene) {
    constexpr uint32_t kSize = 64;
    auto dawn = GpuSurface::create_dawn();
    REQUIRE(!(!dawn));
    REQUIRE(!(!dawn->initialize({.width = kSize, .height = kSize})));
    REQUIRE(!(dawn->adapter_info().backend_type == "Null"));

    TextureDrawableGpu gpu(*dawn);
    auto skia = SkiaSurface::create(gpu, {.width = kSize, .height = kSize});
    REQUIRE(!(!skia || !skia->is_available()));
    REQUIRE(skia->set_persistent_scene(true));

    // Two drawables, as a swapchain rotates them: frame 1 presents into the
    // first, frame 2 into the second.
    wgpu::Texture drawable_1 = make_drawable_texture(*dawn, kSize, kSize);
    wgpu::Texture drawable_2 = make_drawable_texture(*dawn, kSize, kSize);
    REQUIRE(drawable_1);
    REQUIRE(drawable_2);

    // Frame 1 paints the whole scene red.
    gpu.set_drawable(&drawable_1);
    REQUIRE(gpu.begin_frame());
    auto* frame_1 = skia->begin_frame();
    REQUIRE(frame_1 != nullptr);
    frame_1->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
    frame_1->fill_rect(0.0f, 0.0f, 64.0f, 64.0f);
    REQUIRE(skia->end_frame() == vellum::render::FrameOutcome::presented);
    gpu.end_frame();

    // Frame 2 repaints only the left half, blue: the right half is retained.
    gpu.set_drawable(&drawable_2);
    REQUIRE(gpu.begin_frame());
    auto* frame_2 = skia->begin_frame();
    REQUIRE(frame_2 != nullptr);
    frame_2->set_fill_color(vellum::canvas::Color::rgba8(0, 0, 255));
    frame_2->fill_rect(0.0f, 0.0f, 32.0f, 64.0f);
    REQUIRE(skia->end_frame() == vellum::render::FrameOutcome::presented);
    gpu.end_frame();
    REQUIRE(skia->wait_for_submitted_work());

    auto* context = skia->graphite_context();
    REQUIRE(context != nullptr);
    std::vector<uint8_t> px_1;
    std::vector<uint8_t> px_2;
    REQUIRE(read_drawable(gpu, drawable_1, px_1));
    REQUIRE(read_drawable(gpu, drawable_2, px_2));

    // Frame 1's drawable holds frame 1's scene: frame 2's later scene draws
    // did not reach back into a blit that shares the scene's texture. This
    // fails only if the blit leaves its own frame's recording (a cached view,
    // a deferred blit); it guards that ordering rather than probing a hazard
    // the current code has.
    CHECK(pixel_is(px_1, kSize, 16, 32, 255, 0, 0));
    CHECK(pixel_is(px_1, kSize, 48, 32, 255, 0, 0));
    // Frame 2's drawable shows frame 2: its repaint plus the retained half.
    CHECK(pixel_is(px_2, kSize, 16, 32, 0, 0, 255));
    CHECK(pixel_is(px_2, kSize, 48, 32, 255, 0, 0));
}

FRAMEWORK_TEST(the_readback_fallback_keeps_the_scene_blit_free_of_snapshot_warnings) {
    constexpr uint32_t kSize = 64;
    auto dawn = GpuSurface::create_dawn();
    REQUIRE(!(!dawn));
    REQUIRE(!(!dawn->initialize({.width = kSize, .height = kSize})));
    REQUIRE(!(dawn->adapter_info().backend_type == "Null"));

    TextureDrawableGpu gpu(*dawn);
    auto skia = SkiaSurface::create(gpu, {.width = kSize, .height = kSize});
    REQUIRE(!(!skia || !skia->is_available()));
    REQUIRE(skia->set_persistent_scene(true));
    wgpu::Texture drawable = make_drawable_texture(*dawn, kSize, kSize);
    REQUIRE(drawable);
    gpu.set_drawable(&drawable);

    // Restores the asynchronous readback even when an assertion throws.
    struct AsyncReadbackOff {
        AsyncReadbackOff() {
            SkiaSurface::set_async_readback_for_testing(false);
        }
        ~AsyncReadbackOff() {
            SkiaSurface::set_async_readback_for_testing(true);
        }
    };

    auto paint = [](vellum::canvas::Canvas& canvas, vellum::canvas::Color color, float width) {
        canvas.set_fill_color(color);
        canvas.fill_rect(0.0f, 0.0f, width, 64.0f);
    };

    // Frame 1 paints the scene red and blits it.
    REQUIRE(gpu.begin_frame());
    auto* frame_1 = skia->begin_frame();
    REQUIRE(frame_1 != nullptr);
    paint(*frame_1, vellum::canvas::Color::rgba8(255, 0, 0), 64.0f);
    REQUIRE(skia->end_frame() == vellum::render::FrameOutcome::presented);
    gpu.end_frame();
    REQUIRE(skia->wait_for_submitted_work());

#if !defined(_WIN32)
    StderrCapture captured;
    REQUIRE(captured.active());
#endif

    // Frame 2 repaints the left half blue and reads the scene back through
    // the fallback a timed-out readback takes, then blits as usual. Frame 3
    // blits again, which is where a snapshot taken by the fallback would make
    // Graphite warn about mixing the two image APIs.
    std::vector<uint8_t> px;
    uint32_t pw = 0;
    uint32_t ph = 0;
    bool fallback_read = false;
    {
        AsyncReadbackOff fallback;
        REQUIRE(gpu.begin_frame());
        auto* frame_2 = skia->begin_frame();
        REQUIRE(frame_2 != nullptr);
        paint(*frame_2, vellum::canvas::Color::rgba8(0, 0, 255), 32.0f);
        fallback_read = skia->read_current_rgba(px, pw, ph);
        REQUIRE(vellum::render::frame_reached_output(skia->end_frame()));
        gpu.end_frame();
    }
    REQUIRE(gpu.begin_frame());
    auto* frame_3 = skia->begin_frame();
    REQUIRE(frame_3 != nullptr);
    paint(*frame_3, vellum::canvas::Color::rgba8(0, 255, 0), 8.0f);
    REQUIRE(skia->end_frame() == vellum::render::FrameOutcome::presented);
    gpu.end_frame();
    REQUIRE(skia->wait_for_submitted_work());

#if !defined(_WIN32)
    const std::string log = captured.text();
    CHECK(log.find("Intermingling makeImageSnapshot and asImage") == std::string::npos);
#endif

    // On Graphite the synchronous fallback cannot read a texture-backed image
    // without a context, so it reports failure rather than handing back
    // pixels; it must still leave the scene and the blits intact.

    // The drawable shows frame 3: the blits after the fallback still work.
    std::vector<uint8_t> shown;
    auto* context = skia->graphite_context();
    REQUIRE(context != nullptr);
    REQUIRE(read_drawable(gpu, drawable, shown));
    CHECK(pixel_is(shown, kSize, 4, 32, 0, 255, 0));
    CHECK(pixel_is(shown, kSize, 16, 32, 0, 0, 255));
    CHECK(pixel_is(shown, kSize, 48, 32, 255, 0, 0));
}

FRAMEWORK_TEST(a_mapping_that_completes_after_the_wait_timed_out_still_has_its_state) {
    // The waiter's frame is gone by the time a late mapping completes; the
    // completion handler must own its state rather than point into that frame.
    auto state = std::make_shared<skia_surface_test::MapState>();
    std::weak_ptr<skia_surface_test::MapState> watcher = state;
    auto completion = skia_surface_test::make_map_completion(state);

    // The mapping never completes inside the wait, so the wait times out.
    CHECK_FALSE(skia_surface_test::wait_for_map(*state, [] {}, std::chrono::milliseconds(5)));
    state.reset();  // the waiter's reference goes away, as when read_drawable returns

    auto owned = watcher.lock();
    REQUIRE(owned != nullptr);  // only the completion handler can be keeping it alive
    owned.reset();
    completion(wgpu::MapAsyncStatus::Success, wgpu::StringView{});  // the late completion
    owned = watcher.lock();
    REQUIRE(owned != nullptr);
    CHECK(owned->done);
    CHECK(owned->ok);
    // A completed mapping is what the wait reports as success.
    CHECK(skia_surface_test::wait_for_map(*owned, [] {}, std::chrono::milliseconds(5)));
}

FRAMEWORK_TEST(resize_keeps_frames_working) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(!(!gpu));

    GpuSurface::Config gpu_config{};
    gpu_config.width = 200;
    gpu_config.height = 200;

    REQUIRE(!(!gpu->initialize(gpu_config)));

    auto skia = SkiaSurface::create(*gpu, {.width = 200, .height = 200});
    REQUIRE(!(!skia || !skia->is_available()));

    // Resize both GpuSurface and SkiaSurface
    gpu->resize(400, 300);
    skia->resize(400, 300);

    // Should still work after resize
    REQUIRE(gpu->begin_frame());
    auto* canvas = skia->begin_frame();
    REQUIRE(canvas != nullptr);
    canvas->fill_rect(0, 0, 400, 300);
    skia->end_frame();
    gpu->end_frame();
}

#if SK_MILESTONE >= 160
FRAMEWORK_TEST(idle_and_live_graphite_cache_limits_fit_the_process_budget) {
    constexpr std::size_t process_budget = 512U * 1024U * 1024U;
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(gpu && gpu->initialize({.width = 16, .height = 16}));

    auto idle = SkiaSurface::create(*gpu, {.width = 16, .height = 16});
    REQUIRE(idle && idle->gpu_cache_limit() > 0);
    std::vector<std::unique_ptr<SkiaSurface>> live;
    std::size_t live_limits = 0;
    for (int i = 0; i < 8; ++i) {
        auto skia = SkiaSurface::create(*gpu, {.width = 16, .height = 16});
        REQUIRE(skia);
        live_limits += skia->gpu_cache_limit();
        CHECK(idle->gpu_cache_limit() + live_limits <= process_budget);
        live.push_back(std::move(skia));
    }
    auto& waiting = live.back();
    REQUIRE(waiting->gpu_cache_limit() == 0);
    idle.reset();

    REQUIRE(gpu->begin_frame());
    auto* canvas = waiting->begin_frame();
    REQUIRE(canvas);
    canvas->fill_rect(0, 0, 16, 16);
    REQUIRE(waiting->end_frame() == vellum::render::FrameOutcome::offscreen);
    CHECK(waiting->gpu_cache_limit() > 0);
    CHECK(live_limits + waiting->gpu_cache_limit() <= process_budget);
    gpu->end_frame();
}

FRAMEWORK_TEST(dawn_pressure_callback_survives_editor_teardown_with_live_device_reference) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(gpu && gpu->initialize({.width = 32, .height = 32}));
    auto skia = SkiaSurface::create(*gpu, {.width = 32, .height = 32});
    REQUIRE(skia);
    const auto limit = skia->gpu_cache_limit();
    auto old_device = *static_cast<wgpu::Device*>(gpu->dawn_device_handle());
    auto old_instance = *static_cast<wgpu::Instance*>(gpu->dawn_instance_handle());

    old_device.InjectError(wgpu::ErrorType::OutOfMemory, "pressure before editor teardown");
    REQUIRE(gpu->begin_frame());
    REQUIRE(skia->begin_frame() == nullptr);
    CHECK(skia->last_frame_outcome() == vellum::render::FrameOutcome::recreate);
    CHECK(skia->gpu_cache_limit() == limit / 2);
    skia.reset();
    gpu.reset();

    auto replacement = GpuSurface::create_dawn();
    REQUIRE(replacement && replacement->initialize({.width = 32, .height = 32}));
    auto fresh = SkiaSurface::create(*replacement, {.width = 32, .height = 32});
    REQUIRE(fresh);
    std::thread late_error([&] {
        old_device.InjectError(wgpu::ErrorType::OutOfMemory, "pressure after editor teardown");
        old_instance.ProcessEvents();
    });
    late_error.join();
    old_device = nullptr;
    old_instance.ProcessEvents();

    REQUIRE(replacement->begin_frame());
    auto* canvas = fresh->begin_frame();
    REQUIRE(canvas);
    canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
    canvas->fill_rect(0, 0, 32, 32);
    REQUIRE(fresh->end_frame() == vellum::render::FrameOutcome::offscreen);
    replacement->end_frame();
    std::vector<std::uint8_t> pixels;
    std::uint32_t width = 0, height = 0;
    REQUIRE(fresh->read_current_rgba(pixels, width, height));
    REQUIRE(width == 32 && height == 32);
    CHECK(pixel_is(pixels, width, 16, 16, 255, 0, 0));
    CHECK(fresh->gpu_cache_limit() == limit);
}

FRAMEWORK_TEST(editor_frame_recreates_graphite_after_dawn_device_loss) {
    auto gpu = GpuSurface::create_dawn();
    REQUIRE(gpu);
    GpuSurface::Config config{};
    config.width = 32;
    config.height = 32;
    REQUIRE(gpu->initialize(config));
    auto skia = SkiaSurface::create(*gpu, {.width = 32, .height = 32});
    REQUIRE(skia);
    REQUIRE(skia->set_persistent_scene(true));

    const auto draw = [&] {
        REQUIRE(gpu->begin_frame());
        auto* canvas = skia->begin_frame();
        REQUIRE(canvas);
        REQUIRE(skia->requires_full_repaint());
        canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
        canvas->fill_rect(0, 0, 32, 32);
        const auto outcome = skia->end_frame();
        gpu->end_frame();
        return outcome;
    };
    REQUIRE(draw() == vellum::render::FrameOutcome::offscreen);
    REQUIRE_FALSE(skia->requires_full_repaint());
    auto* device = static_cast<wgpu::Device*>(gpu->dawn_device_handle());
    device->ForceLoss(wgpu::DeviceLostReason::Unknown, "editor recovery test");
    auto* instance = static_cast<wgpu::Instance*>(gpu->dawn_instance_handle());
    instance->ProcessEvents();

    REQUIRE(draw() == vellum::render::FrameOutcome::offscreen);
    std::vector<uint8_t> pixels;
    std::uint32_t width = 0, height = 0;
    REQUIRE(skia->read_current_rgba(pixels, width, height));
    REQUIRE(width == 32 && height == 32);
    REQUIRE(pixel_is(pixels, width, 16, 16, 255, 0, 0));
}
FRAMEWORK_TEST(a_rejection_during_another_devices_submission_stays_on_its_device) {
    auto bad = GpuSurface::create_dawn();
    auto good = GpuSurface::create_dawn();
    REQUIRE(bad && good && bad->initialize({.width = 32, .height = 24}) &&
            good->initialize({.width = 32, .height = 24}));
    auto bad_skia = SkiaSurface::create(*bad, {.width = 32, .height = 24});
    auto good_skia = SkiaSurface::create(*good, {.width = 32, .height = 24});
    REQUIRE(bad_skia && good_skia);
    static wgpu::Device rejected_device;
    static wgpu::Instance rejected_instance;
    static wgpu::ErrorType error_type;
    rejected_device = *static_cast<wgpu::Device*>(bad->dawn_device_handle());
    rejected_instance = *static_cast<wgpu::Instance*>(bad->dawn_instance_handle());
    struct Reset {
        ~Reset() {
            SkiaSurface::set_insert_outcome_hook_for_testing(nullptr);
            rejected_device = nullptr;
            rejected_instance = nullptr;
        }
    } reset;
    const auto reject_on_other_device = [](bool accepted) {
        rejected_device.InjectError(error_type, "device-local rejection test");
        rejected_instance.ProcessEvents();
        return accepted;
    };
    SkiaSurface::set_insert_outcome_hook_for_testing(reject_on_other_device);
    const auto draw = [](GpuSurface& gpu, SkiaSurface& skia) {
        REQUIRE(gpu.begin_frame());
        auto* canvas = skia.begin_frame();
        REQUIRE(canvas);
        canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
        canvas->fill_rect(0, 0, 32, 24);
        return skia.present_frame(gpu, skia.end_frame());
    };
    for (auto type : {wgpu::ErrorType::Validation, wgpu::ErrorType::Internal}) {
        error_type = type;
        CHECK(draw(*good, *good_skia) == vellum::render::FrameOutcome::offscreen);
        CHECK(draw(*bad, *bad_skia) == vellum::render::FrameOutcome::failed);
    }
}

FRAMEWORK_TEST(two_installed_editors_recover_without_cross_device_stale_frames) {
    auto first_gpu = GpuSurface::create_dawn();
    auto second_gpu = GpuSurface::create_dawn();
    REQUIRE(first_gpu && second_gpu);
    REQUIRE(first_gpu->initialize({.width = 32, .height = 24}));
    REQUIRE(second_gpu->initialize({.width = 40, .height = 20}));
    REQUIRE(first_gpu->adapter_info().backend_type != "Null");
    REQUIRE(second_gpu->adapter_info().backend_type != "Null");
    auto first = SkiaSurface::create(*first_gpu, {.width = 32, .height = 24});
    auto second = SkiaSurface::create(*second_gpu, {.width = 40, .height = 20});
    REQUIRE(first && second);
    const auto draw = [](GpuSurface& gpu, SkiaSurface& surface,
                         vellum::canvas::Color color) {
        REQUIRE(gpu.begin_frame());
        auto* canvas = surface.begin_frame();
        REQUIRE(canvas);
        canvas->set_fill_color(color);
        canvas->fill_rect(0, 0, static_cast<float>(gpu.width()),
                          static_cast<float>(gpu.height()));
        REQUIRE(surface.end_frame() == vellum::render::FrameOutcome::offscreen);
        gpu.end_frame();
    };
    draw(*first_gpu, *first, vellum::canvas::Color::rgba8(255, 0, 0));
    draw(*second_gpu, *second, vellum::canvas::Color::rgba8(0, 0, 255));
    REQUIRE(first_gpu->begin_frame());
    auto* canvas = first->begin_frame();
    REQUIRE(canvas);
    canvas->set_fill_color(vellum::canvas::Color::rgba8(0, 255, 0));
    canvas->fill_rect(0, 0, 32, 24);
    std::vector<uint8_t> in_flight;
    uint32_t read_width = 0;
    uint32_t read_height = 0;
    REQUIRE(first->read_current_rgba(in_flight, read_width, read_height));
    REQUIRE(read_width == 32 && read_height == 24);
    auto* first_device = static_cast<wgpu::Device*>(first_gpu->dawn_device_handle());
    auto* first_instance = static_cast<wgpu::Instance*>(first_gpu->dawn_instance_handle());
    REQUIRE(first_device && first_instance);
    first_device->InjectError(wgpu::ErrorType::OutOfMemory, "duplicate editor pressure one");
    first_device->InjectError(wgpu::ErrorType::OutOfMemory, "duplicate editor pressure two");
    first_instance->ProcessEvents();
    const auto failed = first->end_frame();
    first_gpu->end_frame();
    CHECK(failed == vellum::render::FrameOutcome::recreate ||
          failed == vellum::render::FrameOutcome::failed);
    first_device->ForceLoss(wgpu::DeviceLostReason::Unknown, "editor recovery test");
    first_instance->ProcessEvents();
    draw(*second_gpu, *second, vellum::canvas::Color::rgba8(0, 0, 255));
    draw(*first_gpu, *first, vellum::canvas::Color::rgba8(255, 255, 0));
    std::vector<uint8_t> first_pixels;
    REQUIRE(first->read_current_rgba(first_pixels, read_width, read_height));
    CHECK(read_width == 32 && read_height == 24);
    CHECK(pixel_is(first_pixels, read_width, 16, 12, 255, 255, 0));
    std::vector<uint8_t> second_pixels;
    uint32_t second_width = 0;
    uint32_t second_height = 0;
    REQUIRE(second->read_current_rgba(second_pixels, second_width, second_height));
    CHECK(second_width == 40 && second_height == 20);
    CHECK(pixel_is(second_pixels, second_width, 20, 10, 0, 0, 255));
}
#endif

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    auto probe = GpuSurface::create_dawn();
    GpuSurface::Config config{};
    config.width = 16;
    config.height = 16;
    if (!probe || !probe->initialize(config))
        return framework_test::gpu_unavailable("no Dawn adapter");
    if (probe->adapter_info().backend_type == "Null")
        return framework_test::gpu_unavailable("the Null backend cannot produce raster output");
    auto skia = SkiaSurface::create(*probe, {.width = 16, .height = 16});
    if (!skia || !skia->is_available())
        return framework_test::gpu_unavailable("Skia Graphite surface unavailable");
    skia.reset();
    probe.reset();
    return framework_test::run_all();
}
