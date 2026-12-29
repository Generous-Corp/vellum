#include <vellum/rmlui/dawn_headless.hpp>
#import <vellum/rmlui/metal_render_interface.hpp>
#include <vellum/rmlui/native.hpp>
#include "visual_common.hpp"
#include "dawn_omission_control.hpp"
#include <map>
#import <Foundation/Foundation.h>
#import <ImageIO/ImageIO.h>
#include <RmlUi/Core.h>
#include <cstdio>
#include <stdexcept>
#include <system_error>
using namespace vellum::rmlui;
using namespace vellum::rmlui::metal_test;
namespace {
struct Watchdog { void stage(const char*) {} };
bool load_fonts(DirectoryAssets& assets, std::vector<std::string>& storage) {
    for (const auto& font : kFonts) {
        Asset asset;
        if (assets.load(font.path, asset) != Status::ok)
            return false;
        storage.push_back(std::move(asset.bytes));
        const auto& bytes = storage.back();
        if (!Rml::LoadFontFace(
                Rml::Span<const Rml::byte>(reinterpret_cast<const Rml::byte*>(bytes.data()),
                                           bytes.size()),
                "LatoLatin", font.italic ? Rml::Style::FontStyle::Italic : Rml::Style::FontStyle::Normal,
                static_cast<Rml::Style::FontWeight>(font.weight)))
            return false;
    }
    return true;
}

bool readable_directory(const char* path) {
    std::error_code error;
    return std::filesystem::is_directory(std::filesystem::path(path), error) && !error;
}

std::pair<std::filesystem::path, std::filesystem::path> asset_roots(int argc, char** argv) {
    if (argc == 3 && readable_directory(argv[1]) && readable_directory(argv[2]))
        return {argv[1], argv[2]};
    NSString* resource_path = [[NSBundle mainBundle] resourcePath];
    if (resource_path)
        // The bundle mirrors DirectoryAssets' roots: rmlui/... and fixtures/...
        return {std::filesystem::path(resource_path.UTF8String) / "rmlui",
                std::filesystem::path(resource_path.UTF8String) / "fixtures"};
    return {};
}

// Premultiplied RGBA8 through ImageIO, top row first.
bool decode(const std::vector<Rml::byte>& encoded, std::uint32_t& width, std::uint32_t& height,
            std::vector<std::uint8_t>& rgba) {
    NSData* data = [NSData dataWithBytes:encoded.data() length:encoded.size()];
    CGImageSourceRef source = CGImageSourceCreateWithData((__bridge CFDataRef)data, nullptr);
    if (!source)
        return false;
    CGImageRef image = CGImageSourceCreateImageAtIndex(source, 0, nullptr);
    CFRelease(source);
    if (!image)
        return false;
    width = static_cast<std::uint32_t>(CGImageGetWidth(image));
    height = static_cast<std::uint32_t>(CGImageGetHeight(image));
    bool ok = width > 0 && height > 0;
    if (ok) {
        rgba.assign(static_cast<std::size_t>(width) * height * 4u, 0);
        CGColorSpaceRef space = CGColorSpaceCreateDeviceRGB();
        CGContextRef context = CGBitmapContextCreate(
            rgba.data(), width, height, 8, static_cast<std::size_t>(width) * 4u, space,
            static_cast<CGBitmapInfo>(kCGImageAlphaPremultipliedLast) | kCGBitmapByteOrderDefault);
        CGColorSpaceRelease(space);
        ok = context != nullptr;
        if (ok) {
            CGContextDrawImage(context, CGRectMake(0, 0, width, height), image);
            CGContextRelease(context);
        }
    }
    CGImageRelease(image);
    return ok;
}

bool render_metal(id<MTLDevice> device, id<MTLCommandQueue> queue, MetalRenderInterface& renderer,
                  NativeContext& native, const char* document, Watchdog& watchdog,
                  std::vector<std::uint8_t>& pixels) {
    MTLTextureDescriptor* descriptor =
        [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                           width:kWidth
                                                          height:kHeight
                                                       mipmapped:NO];
    descriptor.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
    descriptor.storageMode = MTLStorageModeShared;
    id<MTLTexture> target = [device newTextureWithDescriptor:descriptor];
    if (!target)
        return false;
    for (int pass = 0; pass < 2; ++pass) { // a second pass, after layout settles
        watchdog.stage("render");
        std::fprintf(stderr, "progress: render %s Metal pass %d\n", document, pass + 1);
        std::fflush(stderr);
        id<MTLCommandBuffer> commands = [queue commandBuffer];
        MetalFrameTarget frame;
        frame.command_buffer = commands;
        frame.target = target;
        frame.viewport = {0.0, 0.0, double(kWidth), double(kHeight), 0.0, 1.0};
        frame.scale = 1.0f;
        renderer.begin_frame(frame);
        native.update();
        native.render();
        renderer.end_frame();
        [commands commit];
        watchdog.stage("command buffer completion");
        [commands waitUntilCompleted];
        if (commands.status != MTLCommandBufferStatusCompleted)
            return false;
    }
    pixels.assign(static_cast<std::size_t>(kWidth) * kHeight * 4u, 0);
    watchdog.stage("readback");
    std::fprintf(stderr, "progress: readback %s Metal\n", document);
    std::fflush(stderr);
    [target getBytes:pixels.data()
         bytesPerRow:kWidth * 4u
          fromRegion:MTLRegionMake2D(0, 0, kWidth, kHeight)
         mipmapLevel:0];
    return true;
}

}
int main(int argc, char** argv) {
    @autoreleasepool {
        try {
            if (argc != 3 || !NativeContext::fonts_enabled())
                throw std::runtime_error("requires font support, RmlUi source and fixture paths");
            auto [root, fixtures] = asset_roots(argc, argv);
            DirectoryAssets assets(root, fixtures);
            gpu_runtime::GpuSurface::Config config;
            config.width = kWidth; config.height = kHeight;
            DawnHeadless dawn(config, [](Rml::Span<const Rml::byte> bytes, Rml::Vector2i& size,
                                        std::vector<Rml::byte>& pixels) {
                std::uint32_t w = 0, h = 0;
                bool ok = decode({bytes.begin(), bytes.end()}, w, h, pixels);
                size = {int(w), int(h)};
                return ok;
            });
            if (dawn.null_backend()) throw std::runtime_error("comparison requires a GPU, not Dawn Null");
            id<MTLDevice> device = MTLCreateSystemDefaultDevice();
            if (!device) throw std::runtime_error("comparison requires a Metal device");
            id<MTLCommandQueue> queue = [device newCommandQueue];
            MetalRenderInterface metal(device);
            if (!metal.valid()) throw std::runtime_error("Metal renderer initialization failed");
            NativeContext keepalive(assets, dawn.renderer());
            if (keepalive.open(1, 1) != Status::ok) throw std::runtime_error("context failed");
            std::vector<std::string> font_bytes;
            {
                NativeContext::Scope scope(keepalive);
                if (!load_fonts(assets, font_bytes)) throw std::runtime_error("font loading failed");
            }
            std::vector<const char*> documents(std::begin(kDocuments), std::end(kDocuments));
            documents.push_back("fixtures/clip_layers.rml");
            documents.push_back("fixtures/layers_filters.rml");
            documents.push_back("fixtures/filters_shaders.rml");
            Watchdog watchdog;
            std::map<std::string, bool> detected;
            for (const char* feature : {"geometry", "textures", "scissor", "clip", "transforms", "layers", "filters", "gradients"})
                detected[feature] = false;
            for (const char* document : documents) {
                std::vector<Rml::byte> frames[2];
                for (int which = 0; which < 2; ++which) {
                    Rml::RenderInterface& renderer = which ? static_cast<Rml::RenderInterface&>(dawn.renderer()) : metal;
                    NativeContext native(assets, renderer);
                    if (native.open(kWidth, kHeight) != Status::ok || native.load_document(document) != Status::ok)
                        throw std::runtime_error("document loading failed");
                    if (!which) {
                        if (!render_metal(device, queue, metal, native, document, watchdog, frames[0]))
                            throw std::runtime_error("Metal frame failed");
                    } else {
                        for (int pass = 0; pass < 2; ++pass) {
                            dawn.begin_frame();
                            native.update(); native.render();
                            dawn.end_frame();
                        }
                        frames[1] = dawn.readback();
                    }
                    native.close();
                }
                if (metal.unsupported_calls() || dawn.renderer().unsupported_calls())
                    throw std::runtime_error("comparison encountered an unsupported feature");
                for (const auto& frame : frames) {
                    bool ink = false;
                    for (std::size_t i = 3; i < frame.size(); i += 4) ink |= frame[i] != 0;
                    if (!ink) throw std::runtime_error("blank frame cannot prove parity");
                }
                auto diff = compare_rgba(frames[1], frames[0]);
                std::printf("%s mean=%.3f within=%.4f\n", document, diff.mean, diff.within);
                if (!within_renderer_tolerance(diff)) throw std::runtime_error("Dawn and Metal pixels differ");
                for (auto& [feature, tripped] : detected) {
                    if (tripped) continue;
                    DawnOmissionControl control(dawn.renderer(), feature);
                    NativeContext native(assets, control);
                    if (native.open(kWidth, kHeight) != Status::ok || native.load_document(document) != Status::ok)
                        throw std::runtime_error("control document loading failed");
                    for (int pass = 0; pass < 2; ++pass) {
                        dawn.begin_frame();
                        native.update(); native.render();
                        dawn.end_frame();
                    }
                    tripped = !within_renderer_tolerance(compare_rgba(dawn.readback(), frames[0]));
                    native.close();
                }
            }
            for (auto& [feature, tripped] : detected) {
                if (!tripped) throw std::runtime_error("comparison missed omitted " + feature);
                std::printf("omitted %s detected\n", feature.c_str());
            }
            return 0;
        } catch (const std::exception& error) {
            std::fprintf(stderr, "%s\n", error.what());
            return 1;
        }
    }
}
