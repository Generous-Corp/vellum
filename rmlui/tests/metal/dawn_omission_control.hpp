#pragma once
#include <vellum/rmlui/dawn_render_interface.hpp>
#include <string_view>

// Suppress one render operation while keeping RmlUi's resource lifecycle.
// Each control must change at least one document beyond the normal tolerance.
class DawnOmissionControl final : public Rml::RenderInterface {
    vellum::rmlui::DawnRenderInterface& r;
    std::string_view omitted;
  public:
    DawnOmissionControl(vellum::rmlui::DawnRenderInterface& renderer, std::string_view feature)
        : r(renderer), omitted(feature) {}
    Rml::CompiledGeometryHandle CompileGeometry(Rml::Span<const Rml::Vertex> v, Rml::Span<const int> i) override {
        return r.CompileGeometry(v, i);
    }
    void RenderGeometry(Rml::CompiledGeometryHandle g, Rml::Vector2f t, Rml::TextureHandle image) override {
        if (omitted != "geometry") r.RenderGeometry(g, t, image);
    }
    void ReleaseGeometry(Rml::CompiledGeometryHandle g) override { r.ReleaseGeometry(g); }
    Rml::TextureHandle LoadTexture(Rml::Vector2i& size, const Rml::String& name) override {
        return omitted == "textures" ? 0 : r.LoadTexture(size, name);
    }
    Rml::TextureHandle GenerateTexture(Rml::Span<const Rml::byte> bytes, Rml::Vector2i size) override {
        if (omitted != "textures") return r.GenerateTexture(bytes, size);
        std::vector<Rml::byte> white(bytes.size(), 255);
        return r.GenerateTexture({white.data(), white.size()}, size);
    }
    void ReleaseTexture(Rml::TextureHandle image) override { r.ReleaseTexture(image); }
    void EnableScissorRegion(bool enable) override { r.EnableScissorRegion(enable); }
    void SetScissorRegion(Rml::Rectanglei region) override { r.SetScissorRegion(omitted == "scissor" ? Rml::Rectanglei::FromSize({512, 512}) : region); }
    void SetTransform(const Rml::Matrix4f* matrix) override { r.SetTransform(omitted == "transforms" ? nullptr : matrix); }
    void EnableClipMask(bool enable) override { r.EnableClipMask(omitted != "clip" && enable); }
    void RenderToClipMask(Rml::ClipMaskOperation op, Rml::CompiledGeometryHandle g, Rml::Vector2f t) override {
        r.RenderToClipMask(op, g, t);
    }
    Rml::LayerHandle PushLayer() override { return r.PushLayer(); }
    void CompositeLayers(Rml::LayerHandle source, Rml::LayerHandle dest, Rml::BlendMode blend,
                         Rml::Span<const Rml::CompiledFilterHandle> filters) override {
        if (omitted != "layers") r.CompositeLayers(source, dest, blend, omitted == "filters" ?
            Rml::Span<const Rml::CompiledFilterHandle>{} : filters);
    }
    void PopLayer() override { r.PopLayer(); }
    Rml::TextureHandle SaveLayerAsTexture() override { return r.SaveLayerAsTexture(); }
    Rml::CompiledFilterHandle SaveLayerAsMaskImage() override { return r.SaveLayerAsMaskImage(); }
    Rml::CompiledFilterHandle CompileFilter(const Rml::String& name, const Rml::Dictionary& p) override {
        return r.CompileFilter(name, p);
    }
    void ReleaseFilter(Rml::CompiledFilterHandle f) override { r.ReleaseFilter(f); }
    Rml::CompiledShaderHandle CompileShader(const Rml::String& name, const Rml::Dictionary& p) override {
        return r.CompileShader(name, p);
    }
    void RenderShader(Rml::CompiledShaderHandle shader, Rml::CompiledGeometryHandle g,
                      Rml::Vector2f t, Rml::TextureHandle image) override {
        if (omitted != "gradients") r.RenderShader(shader, g, t, image);
    }
    void ReleaseShader(Rml::CompiledShaderHandle shader) override { r.ReleaseShader(shader); }
};
