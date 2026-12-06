// A GpuSurface hands its Dawn device to the device-release queue when it is
// destroyed, so the thread that destroys it does not wait for the device's
// worker threads to be joined. Every device is released and the backlog stays
// bounded. The queue's own cases are in device_release_queue_test.cpp.

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <gpu_runtime/gpu_surface.hpp>

#include "detail/device_release.hpp"
#include "webgpu/webgpu_cpp.h"

#include <atomic>
#include <cstdio>
#include <string>

namespace {

using gpu_runtime::detail::device_release_stats;
using gpu_runtime::detail::wait_for_device_releases;

int failures = 0;

void check(bool condition, const char* what) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", what);
        ++failures;
    }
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

int main() {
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
