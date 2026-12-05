// A GpuSurface hands its Dawn device to the device-release queue when it is
// destroyed, so the thread that destroys it does not wait for the device's
// worker threads to be joined. Releases run one at a time, in order, all of
// them finish, and the backlog stays bounded.

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <gpu_runtime/gpu_surface.hpp>

#include "detail/device_release.hpp"
#include "webgpu/webgpu_cpp.h"

#include <atomic>
#include <chrono>
#include <cstring>
#include <cstdio>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace {

using gpu_runtime::detail::device_release_stats;
using gpu_runtime::detail::release_device_in_background;
using gpu_runtime::detail::wait_for_device_releases;
using Clock = std::chrono::steady_clock;

int failures = 0;

void check(bool condition, const char* what) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", what);
        ++failures;
    }
}

void slow_releases_do_not_block_the_caller() {
#if defined(__APPLE__)
    const auto before = device_release_stats();
    const auto caller = std::this_thread::get_id();
    std::atomic<bool> off_caller{true};
    // Each release waits (bounded) until the caller has returned from every
    // handoff. Released inline, the first one would see the flag unset.
    std::atomic<bool> handoffs_returned{false};
    std::atomic<bool> ran_before_handoffs_returned{false};
    std::mutex order_lock;
    std::vector<int> order;
    for (int i = 0; i < 4; ++i) {
        release_device_in_background([&, i] {
            if (std::this_thread::get_id() == caller) off_caller = false;
            const auto deadline = Clock::now() + std::chrono::seconds(5);
            while (!handoffs_returned.load() && Clock::now() < deadline)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
            if (!handoffs_returned.load()) ran_before_handoffs_returned = true;
            const std::lock_guard<std::mutex> lock(order_lock);
            order.push_back(i);
        });
    }
    handoffs_returned = true;
    wait_for_device_releases();
    check(!ran_before_handoffs_returned.load(), "a handoff waited for its release to run");
    check(off_caller.load(), "a release ran on the thread that handed it over");
    check(order == std::vector<int>({0, 1, 2, 3}), "releases did not run one at a time, in order");
    const auto after = device_release_stats();
    check(after.handed_over - before.handed_over == 4, "the queue did not count four handoffs");
    check(after.completed - before.completed == 4, "not every release completed");
#endif
}

void a_burst_of_releases_keeps_a_bounded_backlog() {
#if defined(__APPLE__)
    wait_for_device_releases();
    const auto before = device_release_stats();
    std::atomic<int> ran{0};
    for (int i = 0; i < 12; ++i) {
        release_device_in_background([&] {
            std::this_thread::sleep_for(std::chrono::milliseconds(30));
            ++ran;
        });
    }
    wait_for_device_releases();
    const auto after = device_release_stats();
    check(ran.load() == 12, "a release in the burst did not run");
    check(after.peak_pending <= gpu_runtime::detail::kMaxPendingDeviceReleases,
          "more releases waited on the queue than its bound");
    // The first four fill the queue at once; the fifth arrives while the first
    // is still sleeping, so at least that one runs on the calling thread.
    check(after.inline_released - before.inline_released >= 1,
          "a handoff past the bound did not run on the calling thread");
    check(after.completed - before.completed == after.handed_over - before.handed_over,
          "a queued release did not complete");
#endif
}

bool gpu_device_available() {
    auto probe = gpu_runtime::GpuSurface::create_dawn();
    const bool ok = probe && probe->initialize({.width = 16, .height = 16});
    probe.reset();
    wait_for_device_releases();
    return ok;
}

void a_destroyed_surface_releases_its_device_later() {
    // Many surfaces created and destroyed back to back, as a host does when
    // an editor is closed and reopened quickly: every device is released, and
    // none is left waiting once the queue drains.
    const auto before = device_release_stats();
    int created = 0;
    for (int i = 0; i < 32; ++i) {
        auto gpu = gpu_runtime::GpuSurface::create_dawn();
        if (!gpu || !gpu->initialize({.width = 64, .height = 64})) {
            check(false, "a surface failed to initialize");
            break;
        }
        ++created;
        gpu.reset();
    }
    wait_for_device_releases();
    const auto after = device_release_stats();
    const auto released = (after.completed - before.completed) + (after.inline_released - before.inline_released);
    check(released == static_cast<unsigned>(created), "a destroyed surface's device was not released");
#if defined(__APPLE__)
    check(after.handed_over - before.handed_over > 0,
          "no destroyed surface handed its device to the release queue");
    check(after.peak_pending <= gpu_runtime::detail::kMaxPendingDeviceReleases,
          "closing surfaces back to back kept more devices waiting than the bound");
#endif
    check(after.completed == after.handed_over, "releases were left pending after the queue drained");
}

// The realistic close: the editor has just submitted a frame when the host
// closes it. The surface goes while that work is still on the GPU; the release
// queue must finish or cancel it without crashing, then release the device.
void a_surface_closed_with_work_in_flight_releases_after_it() {
    auto gpu = gpu_runtime::GpuSurface::create_dawn();
    if (!gpu || !gpu->initialize({.width = 64, .height = 64})) {
        check(false, "the in-flight case's surface failed to initialize");
        return;
    }
    wgpu::Device device = *static_cast<wgpu::Device*>(gpu->dawn_device_handle());
    wgpu::Queue queue = *static_cast<wgpu::Queue*>(gpu->dawn_queue_handle());
    wgpu::TextureDescriptor texture_desc{};
    texture_desc.size = {2048, 2048, 1};
    texture_desc.format = wgpu::TextureFormat::RGBA8Unorm;
    texture_desc.usage = wgpu::TextureUsage::RenderAttachment;
    wgpu::Texture target = device.CreateTexture(&texture_desc);
    wgpu::TextureView view = target.CreateView();
    for (int frame = 0; frame < 16; ++frame) {
        wgpu::RenderPassColorAttachment color{};
        color.view = view;
        color.loadOp = wgpu::LoadOp::Clear;
        color.storeOp = wgpu::StoreOp::Store;
        color.clearValue = {frame / 16.0, 0.25, 0.5, 1.0};
        wgpu::RenderPassDescriptor pass_desc{};
        pass_desc.colorAttachmentCount = 1;
        pass_desc.colorAttachments = &color;
        wgpu::CommandEncoder encoder = device.CreateCommandEncoder();
        encoder.BeginRenderPass(&pass_desc).End();
        wgpu::CommandBuffer commands = encoder.Finish();
        queue.Submit(1, &commands);
    }
    std::atomic<bool> work_done_reported{false};
    queue.OnSubmittedWorkDone(wgpu::CallbackMode::AllowSpontaneous,
                              [&](wgpu::QueueWorkDoneStatus, wgpu::StringView) { work_done_reported = true; });
    const auto before = device_release_stats();
    // Close at once: only the surface's own references to the device go here.
    view = nullptr;
    target = nullptr;
    queue = nullptr;
    device = nullptr;
    gpu.reset();
    wait_for_device_releases();
    const auto after = device_release_stats();
    const auto released = (after.completed - before.completed) + (after.inline_released - before.inline_released);
    check(released == 1, "a surface closed with work in flight did not release its device");
    check(work_done_reported.load(), "the submitted work was neither completed nor cancelled by the release");
}

}  // namespace

// Exit status for "no GPU here": a skip, unless the lane is provisioned with a
// GPU, where it is a failure.
#ifdef GPU_RUNTIME_REQUIRE_GPU_DEVICE
constexpr int kNoGpu = 1;
#else
constexpr int kNoGpu = 77;
#endif

int main(int argc, char** argv) {
    const bool surfaces = argc >= 2 && std::strcmp(argv[1], "surfaces") == 0;
    if (!surfaces) {
        slow_releases_do_not_block_the_caller();
        a_burst_of_releases_keeps_a_bounded_backlog();
        if (failures == 0) std::printf("PASS device release queue\n");
        return failures == 0 ? 0 : 1;
    }
    std::string error;
    if (!gpu_runtime::register_native_dawn_bootstrap("org.vellum.device-release-test", &error)) {
        std::printf("%s Dawn bootstrap unavailable: %s\n", kNoGpu == 77 ? "SKIP" : "FAIL", error.c_str());
        return kNoGpu;
    }
    if (!gpu_device_available()) {
        std::printf("%s no Dawn device\n", kNoGpu == 77 ? "SKIP" : "FAIL");
        return kNoGpu;
    }
    a_destroyed_surface_releases_its_device_later();
    a_surface_closed_with_work_in_flight_releases_after_it();
    if (failures == 0) std::printf("PASS device release surfaces\n");
    return failures == 0 ? 0 : 1;
}
