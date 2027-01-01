#pragma once
#include <gpu_runtime/gpu_surface.hpp>
#include <webgpu/webgpu_cpp.h>
#include <stdexcept>
namespace vellum::rmlui::dawn_detail {
inline bool device_lost(gpu_runtime::GpuSurface& runtime) {
    auto device = *static_cast<wgpu::Device*>(runtime.dawn_device_handle());
    auto instance = *static_cast<wgpu::Instance*>(runtime.dawn_instance_handle());
    wgpu::FutureWaitInfo wait{};
    wait.future = device.GetLostFuture();
    auto status = instance.WaitAny(1, &wait, 0);
    if (status != wgpu::WaitStatus::Success && status != wgpu::WaitStatus::TimedOut)
        throw std::runtime_error("Dawn device status is unavailable");
    return wait.completed;
}
}
