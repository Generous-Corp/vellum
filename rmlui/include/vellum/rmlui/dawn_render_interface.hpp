#pragma once

#include <RmlUi/Core/RenderInterface.h>
#include <gpu_runtime/gpu_surface.hpp>
#include <functional>
#include <memory>
#include <vector>

namespace vellum::rmlui {

// Handles are pointers to the matching Dawn C++ wrapper, as in GpuSurface.
// The caller submits the encoder after end_frame(). Output is premultiplied.
struct DawnFrameTarget {
    void* command_encoder = nullptr;
    void* texture = nullptr;
    float scale = 1;
    bool clear = true;
};

class DawnRenderInterface final : public Rml::RenderInterface {
  public:
    using ImageDecoder = std::function<bool(Rml::Span<const Rml::byte>, Rml::Vector2i&,
                                            std::vector<Rml::byte>&)>;
    explicit DawnRenderInterface(gpu_runtime::GpuSurface& device, ImageDecoder decoder = {});
    ~DawnRenderInterface() override;
    // Rebuild GPU resources after the runtime replaces a lost device. RmlUi's
    // geometry retains its CPU source data. Registered RmlUi contexts release
    // their textures so the next render regenerates them on the new device.
    // Does nothing when the runtime still has the same device.
    void restore_device(gpu_runtime::GpuSurface& device);
    void begin_frame(const DawnFrameTarget& frame);
    void end_frame();
    // Drop an open frame, for example after a call in it threw. The caller must
    // not submit its encoder. Does nothing when no frame is open.
    void abandon_frame() noexcept;
    std::size_t unsupported_calls() const noexcept;
    Rml::CompiledGeometryHandle CompileGeometry(Rml::Span<const Rml::Vertex>, Rml::Span<const int>) override;
    void RenderGeometry(Rml::CompiledGeometryHandle, Rml::Vector2f, Rml::TextureHandle) override;
    void ReleaseGeometry(Rml::CompiledGeometryHandle) override;
    Rml::TextureHandle LoadTexture(Rml::Vector2i&, const Rml::String&) override;
    Rml::TextureHandle GenerateTexture(Rml::Span<const Rml::byte>, Rml::Vector2i) override;
    void ReleaseTexture(Rml::TextureHandle) override;
    void EnableScissorRegion(bool) override;
    void SetScissorRegion(Rml::Rectanglei) override;
    void SetTransform(const Rml::Matrix4f*) override;
    void EnableClipMask(bool) override;
    void RenderToClipMask(Rml::ClipMaskOperation, Rml::CompiledGeometryHandle, Rml::Vector2f) override;
    Rml::LayerHandle PushLayer() override;
    void CompositeLayers(Rml::LayerHandle, Rml::LayerHandle, Rml::BlendMode,
                         Rml::Span<const Rml::CompiledFilterHandle>) override;
    void PopLayer() override;
    Rml::TextureHandle SaveLayerAsTexture() override;
    Rml::CompiledFilterHandle SaveLayerAsMaskImage() override;
    Rml::CompiledFilterHandle CompileFilter(const Rml::String&, const Rml::Dictionary&) override;
    void ReleaseFilter(Rml::CompiledFilterHandle) override;
    Rml::CompiledShaderHandle CompileShader(const Rml::String&, const Rml::Dictionary&) override;
    void RenderShader(Rml::CompiledShaderHandle, Rml::CompiledGeometryHandle,
                      Rml::Vector2f, Rml::TextureHandle) override;
    void ReleaseShader(Rml::CompiledShaderHandle) override;
  private:
    struct State;
    std::unique_ptr<State> state_;
};
}
