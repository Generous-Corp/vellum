#include <vellum/rmlui/dawn_render_interface.hpp>
#include <webgpu/webgpu_cpp.h>
#include <RmlUi/Core/DecorationTypes.h>
#include <RmlUi/Core/Dictionary.h>
#include <chrono>
#include <cstdio>
#include <stdexcept>
#include <thread>

using namespace vellum::rmlui;
void check(bool ok, const char* message) { if (!ok) throw std::runtime_error(message); }
void validate(wgpu::Device device, wgpu::Instance instance) {
    struct Result { bool done = false, valid = false; };
    auto result = std::make_shared<Result>();
    device.PopErrorScope(wgpu::CallbackMode::AllowProcessEvents,
        [result](wgpu::PopErrorScopeStatus status, wgpu::ErrorType error, wgpu::StringView message) {
            result->valid = status == wgpu::PopErrorScopeStatus::Success && error == wgpu::ErrorType::NoError;
            if (!result->valid) std::fprintf(stderr, "%.*s\n", int(message.length), message.data);
            result->done = true;
        });
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
    while (!result->done && std::chrono::steady_clock::now() < deadline) {
        instance.ProcessEvents();
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    check(result->done && result->valid, "Dawn validation failed");
}
// None of these calls may cost the frame that follows it.
void check_recoverable_calls(DawnRenderInterface& renderer, gpu_runtime::GpuSurface& runtime,
                             wgpu::Device device, Rml::CompiledGeometryHandle geometry) {
    wgpu::TextureDescriptor td{};
    td.size = {64, 64, 1};
    td.format = wgpu::TextureFormat::RGBA8Unorm;
    td.usage = wgpu::TextureUsage::RenderAttachment;
    auto target = device.CreateTexture(&td);
    auto frame = [&](auto draw) {
        auto encoder = device.CreateCommandEncoder();
        renderer.begin_frame({&encoder, &target});
        draw();
        renderer.end_frame();
        auto commands = encoder.Finish();
        device.GetQueue().Submit(1, &commands);
    };
    wgpu::Limits limits{};
    check(device.GetLimits(&limits) == wgpu::Status::Success, "device limits missing");
    const int over = int(limits.maxTextureDimension2D) + 1;
    const std::vector<Rml::byte> bytes(std::size_t(over) * 4);
    for (Rml::Vector2i size : {Rml::Vector2i(over, 1), Rml::Vector2i(1, over)})
        check(renderer.GenerateTexture({bytes.data(), bytes.size()}, size) == 0, "oversized texture accepted");
    Rml::TextureHandle saved = 0;
    frame([&] {
        renderer.EnableScissorRegion(true);
        renderer.SetScissorRegion(Rml::Rectanglei::FromSize({64, 64}));
        auto layer = renderer.PushLayer();
        renderer.RenderGeometry(geometry, {}, 0);
        for (auto blend : {Rml::BlendMode::Blend, Rml::BlendMode::Replace})
            renderer.CompositeLayers(layer, layer, blend, {});
        saved = renderer.SaveLayerAsTexture();
        renderer.PopLayer();
    });
    renderer.restore_device(runtime);
    frame([&] { renderer.RenderGeometry(geometry, {}, saved); });
    bool refused = false;
    try { frame([&] { renderer.PushLayer(); }); }
    catch (const std::runtime_error&) { refused = true; }
    check(refused, "unbalanced layer stack accepted");
    renderer.abandon_frame();
    frame([&] { renderer.RenderGeometry(geometry, {}, saved); });
    renderer.ReleaseTexture(saved);
}
int main(int argc, char**) {
    try {
        auto runtime = gpu_runtime::GpuSurface::create_dawn();
        gpu_runtime::GpuSurface::Config config;
        config.backend_preference = gpu_runtime::GpuSurface::AdapterBackendPreference::null_backend;
        check(runtime->initialize(config), "Null runtime failed");
        check(runtime->adapter_info().null_backend, "test must use Null");
        auto device = *static_cast<wgpu::Device*>(runtime->dawn_device_handle());
        auto instance = *static_cast<wgpu::Instance*>(runtime->dawn_instance_handle());
        device.PushErrorScope(wgpu::ErrorFilter::Validation);
        DawnRenderInterface renderer(*runtime);
        const Rml::Vertex vertices[] = {{{0, 0}, {128, 0, 0, 128}, {0, 0}},
            {{32, 0}, {128, 0, 0, 128}, {1, 0}}, {{0, 32}, {128, 0, 0, 128}, {0, 1}}};
        const int indices[] = {0, 1, 2};
        auto geometry = renderer.CompileGeometry({vertices, 3}, {indices, 3});
        const int bad_indices[] = {0, 1, 3};
        check(renderer.CompileGeometry({vertices, 3}, {bad_indices, 3}) == 0, "invalid index accepted");
        const Rml::byte rgba[] = {255, 255, 255, 255};
        auto image = renderer.GenerateTexture({rgba, 4}, {1, 1});
        check(geometry && image, "resource allocation failed");
        for (int iteration = 0; iteration < 2; ++iteration) {
            wgpu::TextureDescriptor td{};
            td.size = {64, 64, 1};
            td.format = wgpu::TextureFormat::RGBA8Unorm;
            td.usage = wgpu::TextureUsage::RenderAttachment | wgpu::TextureUsage::CopySrc;
            auto target = device.CreateTexture(&td);
            auto encoder = device.CreateCommandEncoder();
            renderer.begin_frame({&encoder, &target});
            renderer.EnableScissorRegion(true);
            renderer.SetScissorRegion(Rml::Rectanglei::FromSize({64, 64}));
            renderer.RenderGeometry(geometry, {}, image);
            for (auto operation : {Rml::ClipMaskOperation::Set, Rml::ClipMaskOperation::Intersect,
                                   Rml::ClipMaskOperation::SetInverse})
                renderer.RenderToClipMask(operation, geometry, {});
            renderer.EnableClipMask(true);
            renderer.RenderGeometry(geometry, {}, 0);
            renderer.EnableClipMask(false);
            auto layer = renderer.PushLayer();
            renderer.RenderGeometry(geometry, {}, 0);
            auto saved = renderer.SaveLayerAsTexture();
            auto mask = renderer.SaveLayerAsMaskImage();
            for (const char* name : {"opacity", "brightness", "contrast", "invert", "grayscale",
                                     "sepia", "hue-rotate", "saturate", "blur", "drop-shadow"}) {
                Rml::Dictionary params;
                params["sigma"] = Rml::Variant(8.f);
                auto filter = renderer.CompileFilter(name, params);
                check(filter != 0, "filter missing");
                renderer.CompositeLayers(layer, 0, Rml::BlendMode::Blend, {&filter, 1});
                renderer.ReleaseFilter(filter);
            }
            renderer.CompositeLayers(layer, 0, Rml::BlendMode::Replace, {&mask, 1});
            renderer.PopLayer();
            renderer.RenderGeometry(geometry, {}, saved);
            renderer.ReleaseTexture(saved);
            renderer.ReleaseFilter(mask);
            for (const char* name : {"linear-gradient", "radial-gradient", "conic-gradient"}) {
                for (bool repeating : {false, true}) {
                    Rml::ColorStopList stops;
                    for (int i = 0; i < 2; ++i) {
                        Rml::ColorStop stop;
                        stop.color = Rml::Colourb(255, 0, 0, 255).ToPremultiplied();
                        stop.position = Rml::NumericValue(float(i), Rml::Unit::NUMBER);
                        stops.push_back(stop);
                    }
                    Rml::Dictionary params;
                    params["color_stop_list"] = Rml::Variant(stops);
                    params["p1"] = Rml::Variant(Rml::Vector2f(1, 1));
                    params["repeating"] = Rml::Variant(repeating);
                    auto shader = renderer.CompileShader(name, params);
                    check(shader != 0, "gradient missing");
                    renderer.RenderShader(shader, geometry, {}, 0);
                    renderer.ReleaseShader(shader);
                }
            }
            renderer.end_frame();
            auto commands = encoder.Finish();
            device.GetQueue().Submit(1, &commands);
            if (iteration == 0) {
                validate(device, instance);
                device.Destroy();
                instance.ProcessEvents();
                auto replacement = gpu_runtime::GpuSurface::create_dawn();
                check(replacement->initialize(config), "replacement device failed");
                auto new_device = *static_cast<wgpu::Device*>(replacement->dawn_device_handle());
                check(new_device.Get() != device.Get(), "device replacement reused the old device");
                device = new_device;
                instance = *static_cast<wgpu::Instance*>(replacement->dawn_instance_handle());
                device.PushErrorScope(wgpu::ErrorFilter::Validation);
                renderer.restore_device(*replacement);
                runtime = std::move(replacement);
            }
        }
        check_recoverable_calls(renderer, *runtime, device, geometry);
        check(renderer.unsupported_calls() == 0, "supported feature was refused");
        // A validation error must make the same check fail.
        if (argc > 1) {
            wgpu::BufferDescriptor invalid{};
            invalid.usage = wgpu::BufferUsage::None;
            device.CreateBuffer(&invalid);
        }
        validate(device, instance);
        std::puts("Dawn Null command validation passed; no pixel claim");
        return 0;
    } catch (const std::exception& error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
}
