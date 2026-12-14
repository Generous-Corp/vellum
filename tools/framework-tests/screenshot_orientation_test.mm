// A mark in the top-left corner of the view must stay in the top-left corner of the PNG the
// screenshot backends encode, and of the raw RGBA readback.
#include <vellum/canvas/canvas.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widgets.hpp>

#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#import <ImageIO/ImageIO.h>

#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <string>
#include <unistd.h>
#include <vector>

namespace {

namespace canvas = vellum::canvas;

constexpr uint32_t kSize = 32;
constexpr uint32_t kMark = 8;

// Red marker in the top-left corner only, on the backend's dark background.
class CornerMark final : public vellum::view::View {
public:
    void paint(canvas::Canvas& target) override {
        target.set_fill_color(canvas::Color::rgba8(255, 0, 0));
        target.fill_rect(0, 0, static_cast<float>(kMark), static_cast<float>(kMark));
    }
};

struct Rgba {
    std::vector<uint8_t> px;
    uint32_t w = 0, h = 0;
    bool red_at(uint32_t x, uint32_t y) const {
        const uint8_t* p = &px[(static_cast<size_t>(y) * w + x) * 4];
        return p[0] > 200 && p[1] < 60 && p[2] < 60;
    }
};

Rgba decode(const std::vector<uint8_t>& png) {
    Rgba out;
    @autoreleasepool {
        CFDataRef data = CFDataCreate(nullptr, png.data(), static_cast<CFIndex>(png.size()));
        CGImageSourceRef src = data ? CGImageSourceCreateWithData(data, nullptr) : nullptr;
        CGImageRef image = src ? CGImageSourceCreateImageAtIndex(src, 0, nullptr) : nullptr;
        if (image) {
            out.w = static_cast<uint32_t>(CGImageGetWidth(image));
            out.h = static_cast<uint32_t>(CGImageGetHeight(image));
            out.px.assign(static_cast<size_t>(out.w) * out.h * 4, 0);
            CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
            // Drawn upright, row 0 of a bitmap context's memory is the top row of the image.
            CGContextRef ctx = CGBitmapContextCreate(out.px.data(), out.w, out.h, 8, out.w * 4, cs,
                                                     kCGImageAlphaPremultipliedLast);
            CGColorSpaceRelease(cs);
            if (ctx) {
                CGContextDrawImage(ctx, CGRectMake(0, 0, out.w, out.h), image);
                CGContextRelease(ctx);
            } else {
                out = {};
            }
        }
        if (image) CGImageRelease(image);
        if (src) CFRelease(src);
        if (data) CFRelease(data);
    }
    return out;
}

int failures = 0;

void expect(bool ok, const char* what) {
    if (!ok) {
        std::fprintf(stderr, "FAIL: %s\n", what);
        ++failures;
    }
}

void check_png(vellum::view::ScreenshotBackend backend, const char* name) {
    CornerMark view;
    const auto png = vellum::view::render_to_png(view, kSize, kSize, 1.0f, backend);
    const Rgba img = decode(png);
    char msg[160];
    std::snprintf(msg, sizeof msg, "%s PNG decodes to %ux%u", name, kSize, kSize);
    expect(img.w == kSize && img.h == kSize, msg);
    if (img.w != kSize || img.h != kSize) return;
    std::snprintf(msg, sizeof msg, "%s: the marker is in the top-left corner", name);
    expect(img.red_at(2, 2), msg);
    std::snprintf(msg, sizeof msg, "%s: the bottom-left corner is not the marker (control)", name);
    expect(!img.red_at(2, kSize - 3), msg);
    std::snprintf(msg, sizeof msg, "%s: the top-right corner is not the marker (control)", name);
    expect(!img.red_at(kSize - 3, 2), msg);
}

// A captured browser frame reaches the view tree as an ImageView over an image file. The frame's
// top row must stay on top however the file is drawn.
void check_image_view(vellum::view::ScreenshotBackend backend, const char* name) {
    CornerMark source;
    const auto source_png = vellum::view::render_to_png(source, kSize, kSize, 1.0f,
                                                        vellum::view::ScreenshotBackend::skia);
    const auto path = std::filesystem::temp_directory_path() /
                      ("vellum-orientation-capture-" + std::to_string(::getpid()) + ".png");
    {
        std::ofstream out(path, std::ios::binary);
        out.write(reinterpret_cast<const char*>(source_png.data()),
                  static_cast<std::streamsize>(source_png.size()));
    }
    vellum::view::ImageView image;
    image.set_image_path(path.string());
    const auto png = vellum::view::render_to_png(image, kSize, kSize, 1.0f, backend);
    std::error_code ignored;
    std::filesystem::remove(path, ignored);
    const Rgba img = decode(png);
    char msg[160];
    std::snprintf(msg, sizeof msg, "%s ImageView: the image decodes", name);
    expect(img.w == kSize && img.h == kSize, msg);
    if (img.w != kSize || img.h != kSize) return;
    std::snprintf(msg, sizeof msg, "%s ImageView: the marker stays in the top-left corner", name);
    expect(img.red_at(2, 2), msg);
    std::snprintf(msg, sizeof msg, "%s ImageView: the bottom-left corner is not the marker (control)", name);
    expect(!img.red_at(2, kSize - 3), msg);
}

} // namespace

int main() {
    check_image_view(vellum::view::ScreenshotBackend::coregraphics, "coregraphics");
    check_image_view(vellum::view::ScreenshotBackend::skia, "skia");
    check_png(vellum::view::ScreenshotBackend::coregraphics, "coregraphics");
    check_png(vellum::view::ScreenshotBackend::skia, "skia");

    CornerMark view;
    uint32_t w = 0, h = 0;
    Rgba raw;
    raw.px = vellum::view::render_to_rgba(view, kSize, kSize, 1.0f, &w, &h);
    raw.w = w;
    raw.h = h;
    expect(w == kSize && h == kSize && raw.px.size() == static_cast<size_t>(kSize) * kSize * 4,
           "raw RGBA readback has the requested size");
    if (raw.px.size() == static_cast<size_t>(kSize) * kSize * 4) {
        expect(raw.red_at(2, 2), "raw RGBA: the marker is in the top-left corner");
        expect(!raw.red_at(2, kSize - 3), "raw RGBA: the bottom-left corner is not the marker (control)");
    }
    return failures == 0 ? 0 : 1;
}
