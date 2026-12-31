#include <vellum/rmlui/dawn_render_interface.hpp>
#include "dawn_shaders.hpp"
#include "metal_effects.hpp"
#include <webgpu/webgpu_cpp.h>
#include <RmlUi/Core/Core.h>
#include <RmlUi/Core/FileInterface.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <map>
#include <stdexcept>
#include <tuple>

namespace vellum::rmlui {
using namespace metal_detail;
namespace {
struct Params {
    float transform[16]{};
    float translation[4]{};
    float rect[4]{0, 0, 1, 1};
    float data[24][4]{};
};
static_assert(sizeof(Params) == 480);
struct Rect {
    int x0, y0, x1, y1;
    bool empty() const { return x1 <= x0 || y1 <= y0; }
};
struct Geometry {
    std::vector<Rml::Vertex> vertices;
    std::vector<int> indices;
    wgpu::Buffer vertex_buffer, index_buffer;
};
struct Image {
    wgpu::Texture texture;
    Rml::Vector2i size;
    std::vector<Rml::byte> pixels;
};
void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}
}
struct DawnRenderInterface::State {
    wgpu::Device device;
    wgpu::Queue queue;
    wgpu::ShaderModule shader;
    wgpu::BindGroupLayout bindings;
    wgpu::PipelineLayout layout;
    wgpu::Sampler linear, nearest;
    ImageDecoder decoder;
    wgpu::CommandEncoder encoder;
    wgpu::Texture target, stencil, white;
    wgpu::TextureFormat format = wgpu::TextureFormat::Undefined;
    std::vector<wgpu::Texture> layers;
    int depth = 0;
    unsigned width = 0, height = 0, reference = 0;
    float scale = 1;
    unsigned max_texture = 0;
    bool scissor_enabled = false, clip_enabled = false;
    Rml::Rectanglei scissor{};
    Rml::Matrix4f projection, transform;
    std::map<std::uintptr_t, Geometry> geometries;
    std::map<std::uintptr_t, Image> images;
    std::map<std::uintptr_t, Filter> filters;
    std::map<std::uintptr_t, wgpu::Texture> masks;
    std::map<std::uintptr_t, GradientUniforms> gradients;
    std::map<std::tuple<std::string, bool, bool, int, bool>, wgpu::RenderPipeline> pipelines;
    std::uintptr_t next = 1;
    std::size_t unsupported = 0;

    wgpu::Buffer buffer(const void* bytes, std::size_t size, wgpu::BufferUsage usage) {
        wgpu::BufferDescriptor d{};
        d.size = (size + 3) & ~std::size_t(3);
        d.usage = usage | wgpu::BufferUsage::CopyDst;
        auto result = device.CreateBuffer(&d);
        queue.WriteBuffer(result, 0, bytes, size);
        return result;
    }
    wgpu::Texture texture(unsigned w, unsigned h, wgpu::TextureFormat f) {
        wgpu::TextureDescriptor d{};
        d.size = {w, h, 1};
        d.format = f;
        d.usage = wgpu::TextureUsage::RenderAttachment;
        if (f != wgpu::TextureFormat::Stencil8)
            d.usage |= wgpu::TextureUsage::TextureBinding | wgpu::TextureUsage::CopySrc | wgpu::TextureUsage::CopyDst;
        return device.CreateTexture(&d);
    }
    void upload(Image& image) {
        image.texture = texture(image.size.x, image.size.y, wgpu::TextureFormat::RGBA8Unorm);
        wgpu::TexelCopyTextureInfo to{};
        to.texture = image.texture;
        wgpu::TexelCopyBufferLayout bytes{};
        bytes.bytesPerRow = image.size.x * 4;
        bytes.rowsPerImage = image.size.y;
        wgpu::Extent3D extent{unsigned(image.size.x), unsigned(image.size.y), 1};
        queue.WriteTexture(&to, image.pixels.data(), image.pixels.size(), &bytes, &extent);
    }
    void upload(Geometry& g) {
        g.vertex_buffer = buffer(g.vertices.data(), g.vertices.size() * sizeof(Rml::Vertex), wgpu::BufferUsage::Vertex);
        g.index_buffer = buffer(g.indices.data(), g.indices.size() * sizeof(int), wgpu::BufferUsage::Index);
    }
    Rect whole() const { return {0, 0, int(width), int(height)}; }
    Rect region() const {
        if (!scissor_enabled) return whole();
        auto x = [&](int v) { return int(std::lround(std::clamp(double(v) * scale, 0.0, double(width)))); };
        auto y = [&](int v) { return int(std::lround(std::clamp(double(v) * scale, 0.0, double(height)))); };
        return {x(scissor.Left()), y(scissor.Top()), x(scissor.Right()), y(scissor.Bottom())};
    }
    wgpu::RenderPipeline pipeline(const char* fragment, bool geometry, bool blend, int clip, bool colour) {
        auto key = std::make_tuple(std::string(fragment), geometry, blend, clip, colour);
        if (auto i = pipelines.find(key); i != pipelines.end()) return i->second;
        wgpu::VertexAttribute attributes[3]{};
        attributes[0].format = wgpu::VertexFormat::Float32x2;
        attributes[0].offset = offsetof(Rml::Vertex, position);
        attributes[1].format = wgpu::VertexFormat::Unorm8x4;
        attributes[1].offset = offsetof(Rml::Vertex, colour);
        attributes[1].shaderLocation = 1;
        attributes[2].format = wgpu::VertexFormat::Float32x2;
        attributes[2].offset = offsetof(Rml::Vertex, tex_coord);
        attributes[2].shaderLocation = 2;
        wgpu::VertexBufferLayout vertices{};
        vertices.arrayStride = sizeof(Rml::Vertex);
        vertices.attributeCount = 3;
        vertices.attributes = attributes;
        wgpu::BlendState blending{};
        blending.color.srcFactor = blending.alpha.srcFactor = wgpu::BlendFactor::One;
        blending.color.dstFactor = blending.alpha.dstFactor = wgpu::BlendFactor::OneMinusSrcAlpha;
        wgpu::ColorTargetState colour_target{};
        colour_target.format = format;
        colour_target.blend = blend ? &blending : nullptr;
        colour_target.writeMask = colour ? wgpu::ColorWriteMask::All : wgpu::ColorWriteMask::None;
        wgpu::FragmentState frag{};
        frag.module = shader;
        frag.entryPoint = fragment;
        frag.targetCount = 1;
        frag.targets = &colour_target;
        wgpu::DepthStencilState ds{};
        ds.format = wgpu::TextureFormat::Stencil8;
        ds.depthWriteEnabled = wgpu::OptionalBool::False;
        ds.depthCompare = wgpu::CompareFunction::Always;
        ds.stencilFront.compare = clip == 1 ? wgpu::CompareFunction::Equal : wgpu::CompareFunction::Always;
        ds.stencilFront.passOp = clip == 2 ? wgpu::StencilOperation::Replace :
            clip == 3 ? wgpu::StencilOperation::IncrementClamp : wgpu::StencilOperation::Keep;
        ds.stencilBack = ds.stencilFront;
        ds.stencilWriteMask = clip >= 2 ? 255 : 0;
        wgpu::RenderPipelineDescriptor d{};
        d.layout = layout;
        d.vertex.module = shader;
        d.vertex.entryPoint = geometry ? "geometry" : "full";
        d.vertex.bufferCount = geometry ? 1 : 0;
        d.vertex.buffers = geometry ? &vertices : nullptr;
        d.fragment = &frag;
        d.depthStencil = clip < 0 ? nullptr : &ds;
        auto result = device.CreateRenderPipeline(&d);
        pipelines.emplace(key, result);
        return result;
    }
    wgpu::RenderPassEncoder pass(wgpu::Texture destination, bool clear, bool with_stencil) {
        wgpu::RenderPassColorAttachment colour{};
        colour.view = destination.CreateView();
        colour.loadOp = clear ? wgpu::LoadOp::Clear : wgpu::LoadOp::Load;
        colour.storeOp = wgpu::StoreOp::Store;
        wgpu::RenderPassDepthStencilAttachment ds{};
        if (with_stencil) {
            ds.view = stencil.CreateView();
            ds.stencilLoadOp = wgpu::LoadOp::Load;
            ds.stencilStoreOp = wgpu::StoreOp::Store;
        }
        wgpu::RenderPassDescriptor d{};
        d.colorAttachmentCount = 1;
        d.colorAttachments = &colour;
        d.depthStencilAttachment = with_stencil ? &ds : nullptr;
        return encoder.BeginRenderPass(&d);
    }
    void bind(wgpu::RenderPassEncoder& pass, const Params& p, wgpu::Texture image = {}, wgpu::Texture mask = {}) {
        auto uniforms = buffer(&p, sizeof(p), wgpu::BufferUsage::Uniform);
        wgpu::BindGroupEntry entries[5]{};
        for (unsigned i = 0; i < 5; ++i) entries[i].binding = i;
        entries[0].buffer = uniforms;
        entries[0].size = sizeof(p);
        entries[1].textureView = (image ? image : white).CreateView();
        entries[2].textureView = (mask ? mask : white).CreateView();
        entries[3].sampler = linear;
        entries[4].sampler = nearest;
        wgpu::BindGroupDescriptor d{};
        d.layout = bindings;
        d.entryCount = 5;
        d.entries = entries;
        pass.SetBindGroup(0, device.CreateBindGroup(&d));
    }
    void full(wgpu::Texture destination, wgpu::Texture source, const char* fragment,
              Params p, Rect clip, bool blend = false, int stencil_mode = -1,
              wgpu::Texture mask = {}, Rect viewport = {-1, -1, -1, -1}) {
        if (clip.empty()) return;
        auto draw = pass(destination, false, stencil_mode >= 0);
        draw.SetPipeline(pipeline(fragment, false, blend, stencil_mode, stencil_mode < 2));
        if (viewport.x0 < 0) viewport = whole();
        draw.SetViewport(viewport.x0, viewport.y0, viewport.x1 - viewport.x0, viewport.y1 - viewport.y0, 0, 1);
        draw.SetScissorRect(clip.x0, clip.y0, clip.x1 - clip.x0, clip.y1 - clip.y0);
        if (stencil_mode >= 0) draw.SetStencilReference(reference);
        bind(draw, p, source, mask);
        draw.Draw(3);
        draw.End();
    }
    void geometry(Rml::CompiledGeometryHandle handle, Rml::Vector2f translation,
                  const char* fragment, wgpu::Texture image, Params p = {}, int clip = -1) {
        require(depth > 0, "Dawn geometry requires an open frame");
        const auto& g = geometries.at(handle);
        auto r = region();
        if (r.empty()) return;
        if (clip < 0) clip = clip_enabled ? 1 : 0;
        auto draw = pass(layers[depth - 1], false, true);
        draw.SetPipeline(pipeline(fragment, true, true, clip, clip < 2));
        draw.SetStencilReference(reference);
        draw.SetScissorRect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
        auto matrix = projection * transform;
        std::memcpy(p.transform, matrix.data(), sizeof(p.transform));
        p.translation[0] = translation.x;
        p.translation[1] = translation.y;
        bind(draw, p, image);
        draw.SetVertexBuffer(0, g.vertex_buffer);
        draw.SetIndexBuffer(g.index_buffer, wgpu::IndexFormat::Uint32);
        draw.DrawIndexed(g.indices.size());
        draw.End();
    }
    void copy(wgpu::Texture source, wgpu::Texture destination, Rect r) {
        wgpu::TexelCopyTextureInfo from{}, to{};
        from.texture = source;
        from.origin = {unsigned(r.x0), unsigned(r.y0), 0};
        to.texture = destination;
        wgpu::Extent3D size{unsigned(r.x1 - r.x0), unsigned(r.y1 - r.y0), 1};
        encoder.CopyTextureToTexture(&from, &to, &size);
    }
    wgpu::Texture temporary() { return texture(width, height, format); }
    void blur(float sigma, wgpu::Texture image, wgpu::Texture temp, Rect window);
    wgpu::Texture filtered(wgpu::Texture image, Rml::Span<const Rml::CompiledFilterHandle> handles);
};

DawnRenderInterface::DawnRenderInterface(gpu_runtime::GpuSurface& device, ImageDecoder decoder)
    : state_(std::make_unique<State>()) {
    state_->decoder = std::move(decoder);
    restore_device(device);
}
DawnRenderInterface::~DawnRenderInterface() = default;
void DawnRenderInterface::restore_device(gpu_runtime::GpuSurface& runtime) {
    auto& s = *state_;
    require(!s.encoder, "cannot replace the Dawn device during a frame");
    require(runtime.is_initialized() && runtime.dawn_device_handle(), "Dawn runtime is not initialized");
    auto replacement = *static_cast<wgpu::Device*>(runtime.dawn_device_handle());
    // Saved layer textures have no source pixels, so keep them on the same device.
    if (s.device && s.device.Get() == replacement.Get()) return;
    wgpu::Limits limits{};
    require(replacement.GetLimits(&limits) == wgpu::Status::Success, "Dawn device limits are unavailable");
    if (s.device) Rml::ReleaseTextures(this);
    s.device = replacement;
    s.max_texture = limits.maxTextureDimension2D;
    s.queue = s.device.GetQueue();
    s.pipelines.clear();
    s.layers.clear();
    s.stencil = nullptr;
    s.masks.clear();
    s.format = wgpu::TextureFormat::Undefined;
    wgpu::ShaderSourceWGSL code{};
    code.code = dawn_detail::shader;
    wgpu::ShaderModuleDescriptor module{};
    module.nextInChain = &code;
    s.shader = s.device.CreateShaderModule(&module);
    wgpu::BindGroupLayoutEntry entries[5]{};
    for (unsigned i = 0; i < 5; ++i) {
        entries[i].binding = i;
        entries[i].visibility = wgpu::ShaderStage::Vertex | wgpu::ShaderStage::Fragment;
    }
    entries[0].buffer.type = wgpu::BufferBindingType::Uniform;
    entries[0].buffer.minBindingSize = sizeof(Params);
    for (unsigned i : {1u, 2u}) {
        entries[i].texture.sampleType = wgpu::TextureSampleType::Float;
        entries[i].texture.viewDimension = wgpu::TextureViewDimension::e2D;
    }
    entries[3].sampler.type = entries[4].sampler.type = wgpu::SamplerBindingType::Filtering;
    wgpu::BindGroupLayoutDescriptor bd{};
    bd.entryCount = 5;
    bd.entries = entries;
    s.bindings = s.device.CreateBindGroupLayout(&bd);
    wgpu::PipelineLayoutDescriptor pd{};
    pd.bindGroupLayoutCount = 1;
    pd.bindGroupLayouts = &s.bindings;
    s.layout = s.device.CreatePipelineLayout(&pd);
    wgpu::SamplerDescriptor sd{};
    s.nearest = s.device.CreateSampler(&sd);
    sd.minFilter = sd.magFilter = wgpu::FilterMode::Linear;
    s.linear = s.device.CreateSampler(&sd);
    Image white{{}, {1, 1}, {255, 255, 255, 255}};
    s.upload(white);
    s.white = white.texture;
    for (auto& [handle, g] : s.geometries) s.upload(g);
    for (auto& [handle, image] : s.images) {
        if (image.pixels.empty()) image.texture = nullptr;
        else s.upload(image);
    }
}
void DawnRenderInterface::begin_frame(const DawnFrameTarget& frame) {
    auto& s = *state_;
    require(!s.encoder, "Dawn frame is already open");
    require(frame.command_encoder && frame.texture && std::isfinite(frame.scale) && frame.scale > 0,
            "invalid Dawn frame target");
    auto target = *static_cast<wgpu::Texture*>(frame.texture);
    auto format = target.GetFormat();
    require(format == wgpu::TextureFormat::RGBA8Unorm || format == wgpu::TextureFormat::BGRA8Unorm ||
            format == wgpu::TextureFormat::RGBA8UnormSrgb || format == wgpu::TextureFormat::BGRA8UnormSrgb,
            "Dawn target must use RGBA8 or BGRA8");
    if (s.format != format) { s.pipelines.clear(); s.layers.clear(); s.format = format; }
    if (s.width != target.GetWidth() || s.height != target.GetHeight()) s.layers.clear();
    s.width = target.GetWidth(); s.height = target.GetHeight();
    s.target = target;
    s.encoder = *static_cast<wgpu::CommandEncoder*>(frame.command_encoder);
    s.scale = frame.scale;
    s.projection = Rml::Matrix4f::ProjectOrtho(0, s.width / s.scale, s.height / s.scale, 0, -10000, 10000);
    s.transform = Rml::Matrix4f::Identity();
    s.scissor_enabled = s.clip_enabled = false;
    s.reference = 0;
    s.stencil = s.texture(s.width, s.height, wgpu::TextureFormat::Stencil8);
    wgpu::RenderPassDepthStencilAttachment ds{};
    ds.view = s.stencil.CreateView();
    ds.stencilLoadOp = wgpu::LoadOp::Clear;
    ds.stencilStoreOp = wgpu::StoreOp::Store;
    wgpu::RenderPassDescriptor clear{};
    clear.depthStencilAttachment = &ds;
    s.encoder.BeginRenderPass(&clear).End();
    if (s.layers.empty()) s.layers.push_back(s.temporary());
    if (frame.clear) s.pass(s.layers[0], true, false).End();
    else s.copy(target, s.layers[0], s.whole());
    s.depth = 1;
}
void DawnRenderInterface::end_frame() {
    auto& s = *state_;
    require(s.depth == 1, "unbalanced Dawn layer stack");
    s.full(s.target, s.layers[0], "copy", {}, s.whole());
    abandon_frame();
}
void DawnRenderInterface::abandon_frame() noexcept {
    auto& s = *state_;
    s.encoder = nullptr; s.target = nullptr; s.depth = 0;
}
std::size_t DawnRenderInterface::unsupported_calls() const noexcept { return state_->unsupported; }
Rml::CompiledGeometryHandle DawnRenderInterface::CompileGeometry(Rml::Span<const Rml::Vertex> vertices,
                                                                 Rml::Span<const int> indices) {
    if (vertices.empty() || indices.empty()) return 0;
    for (int i : indices) if (i < 0 || std::size_t(i) >= vertices.size()) return 0;
    Geometry g{{vertices.begin(), vertices.end()}, {indices.begin(), indices.end()}, {}, {}};
    state_->upload(g);
    auto handle = state_->next++;
    state_->geometries.emplace(handle, std::move(g));
    return handle;
}
void DawnRenderInterface::RenderGeometry(Rml::CompiledGeometryHandle handle, Rml::Vector2f translation,
                                         Rml::TextureHandle texture) {
    auto& s = *state_;
    auto image = texture ? s.images.at(texture).texture : wgpu::Texture{};
    require(!texture || bool(image), "saved Dawn texture needs regeneration after device loss");
    s.geometry(handle, translation, texture ? "textured" : "colour", image);
}
void DawnRenderInterface::ReleaseGeometry(Rml::CompiledGeometryHandle handle) { state_->geometries.erase(handle); }
Rml::TextureHandle DawnRenderInterface::GenerateTexture(Rml::Span<const Rml::byte> bytes, Rml::Vector2i size) {
    if (size.x <= 0 || size.y <= 0 || bytes.size() != std::size_t(size.x) * std::size_t(size.y) * 4) return 0;
    // Dawn would return an error texture, and drawing it would fail the whole frame.
    if (unsigned(std::max(size.x, size.y)) > state_->max_texture) return 0;
    Image image{{}, size, {bytes.begin(), bytes.end()}};
    state_->upload(image);
    auto handle = state_->next++;
    state_->images.emplace(handle, std::move(image));
    return handle;
}
Rml::TextureHandle DawnRenderInterface::LoadTexture(Rml::Vector2i& size, const Rml::String& name) {
    auto& s = *state_;
    if (!s.decoder) { ++s.unsupported; return 0; }
    auto* files = Rml::GetFileInterface();
    if (!files) return 0;
    auto handle = files->Open(name);
    if (!handle) return 0;
    std::vector<Rml::byte> bytes(files->Length(handle));
    auto count = files->Read(bytes.data(), bytes.size(), handle);
    files->Close(handle);
    if (count != bytes.size()) return 0;
    std::vector<Rml::byte> rgba;
    if (!s.decoder({bytes.data(), bytes.size()}, size, rgba)) return 0;
    return GenerateTexture({rgba.data(), rgba.size()}, size);
}
void DawnRenderInterface::ReleaseTexture(Rml::TextureHandle handle) { state_->images.erase(handle); }
void DawnRenderInterface::EnableScissorRegion(bool enable) { state_->scissor_enabled = enable; }
void DawnRenderInterface::SetScissorRegion(Rml::Rectanglei r) { state_->scissor = r; }
void DawnRenderInterface::SetTransform(const Rml::Matrix4f* t) { state_->transform = t ? *t : Rml::Matrix4f::Identity(); }
void DawnRenderInterface::EnableClipMask(bool enable) { state_->clip_enabled = enable; }
void DawnRenderInterface::RenderToClipMask(Rml::ClipMaskOperation operation,
                                          Rml::CompiledGeometryHandle geometry, Rml::Vector2f translation) {
    auto& s = *state_;
    require(s.depth > 0, "Dawn clip requires a frame");
    if (operation != Rml::ClipMaskOperation::Intersect) {
        s.reference = 0;
        s.full(s.layers[s.depth - 1], {}, "transparent", {}, s.region(), false, 2);
        s.reference = 1;
        s.geometry(geometry, translation, "colour", {}, {}, 2);
        s.reference = operation == Rml::ClipMaskOperation::Set ? 1 : 0;
    } else {
        require(s.reference < 255, "Dawn stencil reference overflow");
        s.geometry(geometry, translation, "colour", {}, {}, 3);
        ++s.reference;
    }
}
Rml::LayerHandle DawnRenderInterface::PushLayer() {
    auto& s = *state_;
    require(s.depth > 0, "Dawn layer requires a frame");
    if (s.layers.size() == std::size_t(s.depth)) s.layers.push_back(s.temporary());
    s.pass(s.layers[s.depth], true, false).End();
    return s.depth++;
}
void DawnRenderInterface::PopLayer() { require(state_->depth > 1, "cannot pop the base layer"); --state_->depth; }
void DawnRenderInterface::CompositeLayers(Rml::LayerHandle source, Rml::LayerHandle destination,
                                          Rml::BlendMode blend, Rml::Span<const Rml::CompiledFilterHandle> filters) {
    auto& s = *state_;
    require(source < std::size_t(s.depth) && destination < std::size_t(s.depth),
            "invalid Dawn composite layers");
    auto image = s.filtered(s.layers[source], filters);
    // RmlUi allows a layer to be drawn onto itself. Dawn cannot sample the
    // texture it draws to, so read a copy; with filters, image already is one.
    if (source == destination && filters.empty()) {
        image = s.temporary();
        s.copy(s.layers[source], image, s.whole());
    }
    s.full(s.layers[destination], image, "copy", {}, s.region(), blend != Rml::BlendMode::Replace,
           s.clip_enabled ? 1 : 0);
}
Rml::TextureHandle DawnRenderInterface::SaveLayerAsTexture() {
    auto& s = *state_;
    require(s.depth > 0 && s.scissor_enabled, "Dawn saved texture requires a scissor");
    auto r = s.region();
    if (r.empty()) return 0;
    Image image{s.texture(r.x1-r.x0, r.y1-r.y0, s.format), {r.x1-r.x0, r.y1-r.y0}, {}};
    s.copy(s.layers[s.depth - 1], image.texture, r);
    auto handle = s.next++;
    s.images.emplace(handle, std::move(image));
    return handle;
}
Rml::CompiledFilterHandle DawnRenderInterface::SaveLayerAsMaskImage() {
    auto& s = *state_;
    require(s.depth > 0, "Dawn saved mask requires a frame");
    auto mask = s.temporary();
    s.copy(s.layers[s.depth - 1], mask, s.whole());
    auto handle = s.next++;
    Filter f; f.kind = FilterKind::MaskImage;
    s.filters.emplace(handle, f);
    s.masks.emplace(handle, mask);
    return handle;
}
Rml::CompiledFilterHandle DawnRenderInterface::CompileFilter(const Rml::String& name, const Rml::Dictionary& params) {
    Filter f;
    if (!compile_filter(name, params, f)) { ++state_->unsupported; return 0; }
    auto handle = state_->next++;
    state_->filters.emplace(handle, f);
    return handle;
}
void DawnRenderInterface::ReleaseFilter(Rml::CompiledFilterHandle handle) {
    state_->filters.erase(handle); state_->masks.erase(handle);
}
Rml::CompiledShaderHandle DawnRenderInterface::CompileShader(const Rml::String& name, const Rml::Dictionary& params) {
    GradientUniforms g{};
    if (!compile_gradient(name, params, g)) { ++state_->unsupported; return 0; }
    auto handle = state_->next++;
    state_->gradients.emplace(handle, g);
    return handle;
}
void DawnRenderInterface::RenderShader(Rml::CompiledShaderHandle shader, Rml::CompiledGeometryHandle geometry,
                                       Rml::Vector2f translation, Rml::TextureHandle) {
    const auto& g = state_->gradients.at(shader);
    Params p;
    p.data[0][0] = float(g.func); p.data[0][1] = float(g.stop_count);
    std::memcpy(p.data[0] + 2, g.p, sizeof(g.p));
    std::memcpy(p.data[1], g.v, sizeof(g.v));
    std::memcpy(p.data[2], g.colours, sizeof(g.colours));
    std::memcpy(p.data[18], g.positions, sizeof(g.positions));
    state_->geometry(geometry, translation, "gradient", {}, p);
}
void DawnRenderInterface::ReleaseShader(Rml::CompiledShaderHandle handle) { state_->gradients.erase(handle); }

void DawnRenderInterface::State::blur(float sigma, wgpu::Texture image, wgpu::Texture temp, Rect window) {
    int level = 0;
    blur_parameters(sigma, level, sigma);
    Rect r = window;
    for (int i = 0; i < level; ++i) {
        r = {(r.x0 + 1) / 2, (r.y0 + 1) / 2, r.x1 / 2, r.y1 / 2};
        if (r.empty()) return;
        Params p;
        p.rect[2] = float(width - width % 2) / width;
        p.rect[3] = float(height - height % 2) / height;
        full(i % 2 ? image : temp, i % 2 ? temp : image, "linear_copy", p, r, false, -1, {},
             {0, 0, int(width / 2), int(height / 2)});
    }
    if (level % 2 == 0) full(temp, image, "copy", {}, r);
    Params p;
    p.data[1][0] = (r.x0 + 0.5f) / width; p.data[1][1] = (r.y0 + 0.5f) / height;
    p.data[1][2] = (r.x1 - 0.5f) / width; p.data[1][3] = (r.y1 - 0.5f) / height;
    blur_weights(sigma, p.data[2]);
    p.data[0][1] = 1.0f / height;
    full(image, temp, "blur", p, r);
    Rect border{std::max(r.x0-1, 0), std::max(r.y0-1, 0),
                std::min(r.x1+1, int(width)), std::min(r.y1+1, int(height))};
    full(temp, {}, "transparent", {}, border);
    p.data[0][0] = 1.0f / width; p.data[0][1] = 0;
    full(temp, image, "blur", p, r);
    p.rect[0] = float(r.x0) / width; p.rect[1] = float(r.y0) / height;
    p.rect[2] = float(r.x1) / width; p.rect[3] = float(r.y1) / height;
    full(image, temp, "linear_copy", p, window, false, -1, {}, window);
    int k = 1 << level;
    Rect expanded{r.x0*k, r.y0*k, r.x1*k, r.y1*k};
    if (expanded.x0 != window.x0 || expanded.y0 != window.y0 ||
        expanded.x1 != window.x1 || expanded.y1 != window.y1)
        full(image, temp, "linear_copy", p, window, false, -1, {}, expanded);
}
wgpu::Texture DawnRenderInterface::State::filtered(wgpu::Texture image,
                                                   Rml::Span<const Rml::CompiledFilterHandle> handles) {
    if (handles.empty()) return image;
    auto source = temporary();
    copy(image, source, whole());
    auto r = region();
    for (auto handle : handles) {
        auto found = filters.find(handle);
        require(found != filters.end(), "unknown Dawn filter handle");
        const auto& f = found->second;
        auto dest = temporary();
        Params p;
        switch (f.kind) {
        case FilterKind::Opacity:
            p.data[0][0] = f.value;
            full(dest, source, "opacity", p, r);
            source = dest;
            break;
        case FilterKind::ColourMatrix:
            std::memcpy(p.data, f.matrix, sizeof(f.matrix));
            full(dest, source, "matrix", p, r);
            source = dest;
            break;
        case FilterKind::Blur:
            blur(f.value * scale, source, dest, r);
            break;
        case FilterKind::DropShadow:
            p.data[0][0] = f.offset.x * scale / width;
            p.data[0][1] = f.offset.y * scale / height;
            p.data[1][0] = (r.x0 + 0.5f) / width; p.data[1][1] = (r.y0 + 0.5f) / height;
            p.data[1][2] = (r.x1 - 0.5f) / width; p.data[1][3] = (r.y1 - 0.5f) / height;
            std::memcpy(p.data[2], f.colour, sizeof(f.colour));
            full(dest, source, "shadow", p, r);
            if (f.value * scale >= 0.5f) blur(f.value * scale, dest, temporary(), r);
            full(dest, source, "copy", {}, r, true);
            source = dest;
            break;
        case FilterKind::MaskImage:
            require(masks.contains(handle), "Dawn mask needs regeneration after device loss");
            full(dest, source, "mask_image", {}, r, false, -1, masks.at(handle));
            source = dest;
            break;
        }
    }
    return source;
}
}
