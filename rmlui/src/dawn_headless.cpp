#include <vellum/rmlui/dawn_headless.hpp>
#include <webgpu/webgpu_cpp.h>
#include "dawn_device_status.hpp"
#include <chrono>
#include <cstring>
#include <stdexcept>
#include <thread>

namespace vellum::rmlui {
struct DawnHeadless::State {
    gpu_runtime::GpuSurface::Config config;
    std::unique_ptr<gpu_runtime::GpuSurface> runtime;
    std::unique_ptr<DawnRenderInterface> renderer;
    wgpu::Texture target;
    wgpu::CommandEncoder encoder;
    wgpu::Device device() const {
        return *static_cast<wgpu::Device*>(runtime->dawn_device_handle());
    }
    void initialize() {
        auto fresh = gpu_runtime::GpuSurface::create_dawn();
        if (!fresh->initialize(config)) throw std::runtime_error("Dawn offscreen initialization failed");
        if (renderer) renderer->restore_device(*fresh);
        runtime = std::move(fresh);
        wgpu::TextureDescriptor td{};
        td.size = {config.width, config.height, 1};
        td.format = wgpu::TextureFormat::RGBA8Unorm;
        td.usage = wgpu::TextureUsage::RenderAttachment | wgpu::TextureUsage::CopySrc;
        target = device().CreateTexture(&td);
    }
};
DawnHeadless::DawnHeadless(gpu_runtime::GpuSurface::Config config, DawnRenderInterface::ImageDecoder decoder)
    : state_(std::make_unique<State>()) {
    if (!config.width || !config.height || config.native_surface_handle)
        throw std::invalid_argument("Dawn offscreen target needs nonzero dimensions and no window");
    state_->config = config;
    state_->initialize();
    state_->renderer = std::make_unique<DawnRenderInterface>(*state_->runtime, std::move(decoder));
}
DawnHeadless::~DawnHeadless() = default;
DawnRenderInterface& DawnHeadless::renderer() { return *state_->renderer; }
bool DawnHeadless::null_backend() const { return state_->runtime->adapter_info().null_backend; }
void DawnHeadless::begin_frame(float scale) {
    auto& s = *state_;
    if (s.encoder) throw std::logic_error("Dawn offscreen frame is already open");
    if (dawn_detail::device_lost(*s.runtime) || !s.runtime->begin_frame()) {
        s.initialize();
        if (!s.runtime->begin_frame()) throw std::runtime_error("Dawn device recovery failed");
    }
    s.encoder = s.device().CreateCommandEncoder();
    s.renderer->begin_frame({&s.encoder, &s.target, scale});
}
void DawnHeadless::end_frame() {
    auto& s = *state_;
    if (!s.encoder) throw std::logic_error("Dawn offscreen frame is not open");
    s.renderer->end_frame();
    auto commands = s.encoder.Finish();
    s.device().GetQueue().Submit(1, &commands);
    s.encoder = nullptr;
    s.runtime->end_frame();
}
void DawnHeadless::abandon_frame() {
    auto& s = *state_;
    s.renderer->abandon_frame();
    if (!s.encoder) return;
    s.encoder = nullptr;
    s.runtime->end_frame();
}
std::vector<Rml::byte> DawnHeadless::readback() {
    auto& s = *state_;
    if (s.encoder) throw std::logic_error("Dawn readback needs a submitted frame");
    if (null_backend()) throw std::runtime_error("Dawn Null cannot provide pixel evidence");
    const std::size_t row = std::size_t(s.config.width) * 4;
    const std::size_t pitch = (row + 255) & ~std::size_t(255);
    wgpu::BufferDescriptor bd{};
    bd.size = pitch * s.config.height;
    bd.usage = wgpu::BufferUsage::CopyDst | wgpu::BufferUsage::MapRead;
    auto staging = s.device().CreateBuffer(&bd);
    auto encoder = s.device().CreateCommandEncoder();
    wgpu::TexelCopyTextureInfo from{};
    from.texture = s.target;
    wgpu::TexelCopyBufferInfo to{};
    to.buffer = staging;
    to.layout.bytesPerRow = pitch;
    to.layout.rowsPerImage = s.config.height;
    wgpu::Extent3D extent{s.config.width, s.config.height, 1};
    encoder.CopyTextureToBuffer(&from, &to, &extent);
    auto commands = encoder.Finish();
    s.device().GetQueue().Submit(1, &commands);
    struct Result { bool done = false, ok = false; };
    auto result = std::make_shared<Result>();
    staging.MapAsync(wgpu::MapMode::Read, 0, bd.size, wgpu::CallbackMode::AllowProcessEvents,
        [result](wgpu::MapAsyncStatus status, wgpu::StringView) {
            result->ok = status == wgpu::MapAsyncStatus::Success;
            result->done = true;
        });
    auto instance = *static_cast<wgpu::Instance*>(s.runtime->dawn_instance_handle());
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
    while (!result->done && std::chrono::steady_clock::now() < deadline) {
        instance.ProcessEvents();
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    if (!result->done || !result->ok) throw std::runtime_error("Dawn readback failed or timed out");
    auto* bytes = static_cast<const Rml::byte*>(staging.GetConstMappedRange());
    if (!bytes) throw std::runtime_error("Dawn readback has no mapped bytes");
    std::vector<Rml::byte> pixels(row * s.config.height);
    for (unsigned y = 0; y < s.config.height; ++y)
        std::memcpy(pixels.data() + y * row, bytes + y * pitch, row);
    staging.Unmap();
    return pixels;
}
}
