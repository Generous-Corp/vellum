// The framework's own Dawn surface, which Windows and Linux ship: which device a
// rejected submission counts against, what happens to an error that arrives
// after the surface is gone, and that a discarded drawable is never presented.
// Dawn can inject validation errors but no internal ones, so those are not
// covered. No window is created. Exits 77 (skipped) when there is no GPU adapter.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <vellum/render/gpu_proc_installer.hpp>
#include <vellum/render/gpu_surface.hpp>
#if defined(VELLUM_TEST_SKIA_SURFACE)
#include <vellum/canvas/canvas.hpp>
#include <vellum/render/skia_surface.hpp>
#endif

#include "webgpu/webgpu_cpp.h"

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <new>
#include <stdexcept>
#include <string>
#include <vector>

#if defined(__APPLE__)
#import <QuartzCore/QuartzCore.h>
#include <malloc/malloc.h>
#endif

#define REQUIRE(expression)                                                    \
    do {                                                                       \
        if (!(expression)) {                                                   \
            ::framework_test::record_failure(#expression, __FILE__, __LINE__); \
            throw std::runtime_error("REQUIRE failed: " #expression);          \
        }                                                                      \
    } while (false)

#if defined(__APPLE__)
// This executable compiles the surface itself, so it can keep the memory the
// surface frees and see a write to it. While `quarantine` is set, a freed block
// is filled with a pattern and never reused.
namespace {
struct Block {
    unsigned char* data;
    std::size_t size;
};
constexpr unsigned char kFreed = 0xDD;
constexpr std::size_t kMaxBlocks = 4096;
Block freed_blocks[kMaxBlocks];
std::size_t freed_count = 0;
thread_local bool quarantine = false;

bool freed_memory_is_untouched() {
    for (std::size_t i = 0; i < freed_count; ++i)
        for (std::size_t j = 0; j < freed_blocks[i].size; ++j)
            if (freed_blocks[i].data[j] != kFreed) return false;
    return true;
}
} // namespace

void* operator new(std::size_t size) {
    if (void* data = std::malloc(size ? size : 1)) return data;
    throw std::bad_alloc();
}
void operator delete(void* data) noexcept {
    if (data && quarantine && freed_count < kMaxBlocks) {
        const auto size = malloc_size(data);
        std::memset(data, kFreed, size);
        freed_blocks[freed_count++] = {static_cast<unsigned char*>(data), size};
        return;
    }
    std::free(data);
}
void operator delete(void* data, std::size_t) noexcept { ::operator delete(data); }
#endif

namespace {

using vellum::render::GpuSurface;
using vellum::render::rejected_gpu_work;

std::unique_ptr<GpuSurface> offscreen() {
    auto surface = GpuSurface::create_dawn();
    GpuSurface::Config config{};
    config.width = 32;
    config.height = 24;
    REQUIRE(surface && surface->initialize(config));
    return surface;
}

wgpu::Device device_of(GpuSurface& surface) {
    return *static_cast<wgpu::Device*>(surface.dawn_device_handle());
}
wgpu::Instance instance_of(GpuSurface& surface) {
    return *static_cast<wgpu::Instance*>(surface.dawn_instance_handle());
}

void inject(GpuSurface& surface, wgpu::ErrorType type) {
    device_of(surface).InjectError(type, "dawn surface error test");
    instance_of(surface).ProcessEvents();
}

FRAMEWORK_TEST(a_rejection_counts_against_its_own_device_only) {
    auto bad = offscreen();
    auto good = offscreen();
    inject(*bad, wgpu::ErrorType::Validation);
    CHECK(rejected_gpu_work(*bad) == 1);
    CHECK(rejected_gpu_work(*good) == 0);
}

FRAMEWORK_TEST(running_out_of_memory_is_not_a_rejection) {
    auto surface = offscreen();
    inject(*surface, wgpu::ErrorType::OutOfMemory);
    CHECK(rejected_gpu_work(*surface) == 0);
}

FRAMEWORK_TEST(an_error_after_the_surface_is_gone_touches_nothing_it_owned) {
    auto surface = offscreen();
    auto device = device_of(*surface);
    auto instance = instance_of(*surface);
#if defined(__APPLE__)
    // Control: the check sees a write to a freed block.
    auto* written = static_cast<unsigned char*>(::operator new(64));
    quarantine = true;
    ::operator delete(written);
    quarantine = false;
    REQUIRE(freed_count == 1 && freed_memory_is_untouched());
    written[8] = 0;
    REQUIRE(!freed_memory_is_untouched());
    written[8] = kFreed;

    quarantine = true;
    surface.reset();
    quarantine = false;
    REQUIRE(freed_count > 1 && freed_count < kMaxBlocks);
#else
    surface.reset();
#endif
    // Ten, so that the log limit is reached and its state is used too.
    for (int i = 0; i < 10; ++i)
        device.InjectError(wgpu::ErrorType::Validation, "after the surface");
    instance.ProcessEvents();
#if defined(__APPLE__)
    CHECK(freed_memory_is_untouched());
#endif
    // A new surface starts clean.
    CHECK(rejected_gpu_work(*offscreen()) == 0);
}

#if defined(__APPLE__)
FRAMEWORK_TEST(a_discarded_drawable_is_never_presented) {
    @autoreleasepool {
        CAMetalLayer* layer = [CAMetalLayer layer];
        layer.drawableSize = CGSizeMake(64, 64);
        auto surface = GpuSurface::create_dawn();
        GpuSurface::Config config{};
        config.width = config.height = 64;
        config.native_surface_handle = (__bridge void*)layer;
        REQUIRE(surface && surface->initialize(config) && surface->has_surface());
        const auto drawable = [&] {
            return *static_cast<wgpu::Texture*>(surface->current_texture_handle()) != nullptr;
        };
        REQUIRE(surface->begin_frame());
        REQUIRE(drawable());
        const auto configures = surface->swapchain_stats().configure_count;
        surface->discard_frame();
        CHECK(!drawable());
        surface->end_frame();
        CHECK(rejected_gpu_work(*surface) == 0);
        // The next frame configures the swapchain again and gets a new drawable.
        REQUIRE(surface->begin_frame());
        CHECK(drawable());
        CHECK(surface->swapchain_stats().configure_count == configures + 1);
        surface->end_frame();
        CHECK(rejected_gpu_work(*surface) == 0);
    }
}
#endif

#if defined(VELLUM_TEST_SKIA_SURFACE)
using vellum::render::FrameOutcome;
using vellum::render::SkiaSurface;

FRAMEWORK_TEST(only_the_frame_whose_device_rejected_work_fails) {
    auto bad = offscreen();
    auto good = offscreen();
    auto bad_skia = SkiaSurface::create(*bad, {.width = 32, .height = 24});
    auto good_skia = SkiaSurface::create(*good, {.width = 32, .height = 24});
    REQUIRE(bad_skia && good_skia);
    static GpuSurface* rejecting;
    rejecting = bad.get();
    struct Reset {
        ~Reset() { SkiaSurface::set_insert_outcome_hook_for_testing(nullptr); }
    } reset;
    const auto draw = [](GpuSurface& gpu, SkiaSurface& skia) {
        REQUIRE(gpu.begin_frame());
        auto* canvas = skia.begin_frame();
        REQUIRE(canvas);
        canvas->set_fill_color(vellum::canvas::Color::rgba8(255, 0, 0));
        canvas->fill_rect(0, 0, 32, 24);
        return skia.present_frame(gpu, skia.end_frame());
    };
    const auto reject = [](bool accepted) {
        inject(*rejecting, wgpu::ErrorType::Validation);
        return accepted;
    };
    SkiaSurface::set_insert_outcome_hook_for_testing(reject);
    CHECK(draw(*good, *good_skia) == FrameOutcome::offscreen);
    CHECK(draw(*bad, *bad_skia) == FrameOutcome::failed);
    // The surface recovers with the next accepted frame.
    SkiaSurface::set_insert_outcome_hook_for_testing(nullptr);
    CHECK(draw(*bad, *bad_skia) == FrameOutcome::offscreen);
}
#endif

} // namespace

int main() {
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    // On Windows and Linux nothing else installs Dawn's functions, as in a plug-in.
    std::string error;
    if (!vellum::render::ensure_editor_dawn_procs(&error)) {
        std::printf("FAIL Dawn's functions: %s\n", error.c_str());
        return 1;
    }
    auto probe = GpuSurface::create_dawn();
    GpuSurface::Config config{};
    config.width = 16;
    config.height = 16;
    if (!probe || !probe->initialize(config))
        return framework_test::gpu_unavailable("no Dawn adapter");
    if (probe->adapter_info().backend_type == "Null")
        return framework_test::gpu_unavailable("only the Null backend is available");
    probe.reset();
    return framework_test::run_all();
}
