// Provenance: written for this module from Apple's ImageIO and CoreGraphics
// documentation. It contains no code from any GPL-licensed project.

#include "metal_image_decode.hpp"

#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#import <ImageIO/ImageIO.h>

#import <dispatch/dispatch.h>

#include <atomic>
#include <mutex>

namespace vellum::rmlui::detail {

namespace {

// `cancelled` is polled between the stages that cost time. A decode that sees it
// set returns false and leaves `out` empty.
bool decode_checked(const std::vector<std::uint8_t>& encoded, int& width, int& height,
                    std::vector<std::uint8_t>& out, const std::atomic<bool>* cancelled) {
    const auto stop = [&] { return cancelled && cancelled->load(std::memory_order_acquire); };
    NSData* data = [NSData dataWithBytesNoCopy:const_cast<std::uint8_t*>(encoded.data())
                                        length:encoded.size()
                                  freeWhenDone:NO];
    CGImageSourceRef source = CGImageSourceCreateWithData((__bridge CFDataRef)data, nullptr);
    if (!source)
        return false;
    CGImageRef image = CGImageSourceCreateImageAtIndex(source, 0, nullptr);
    CFRelease(source);
    if (!image)
        return false;
    if (stop()) {
        CGImageRelease(image);
        return false;
    }
    width = static_cast<int>(CGImageGetWidth(image));
    height = static_cast<int>(CGImageGetHeight(image));
    bool ok = width > 0 && height > 0;
    if (ok) {
        ok = !stop();
    }
    if (ok) {
        out.assign(static_cast<std::size_t>(width) * static_cast<std::size_t>(height) * 4u, 0);
        CGColorSpaceRef colour_space = CGColorSpaceCreateDeviceRGB();
        CGContextRef context = CGBitmapContextCreate(
            out.data(), static_cast<std::size_t>(width), static_cast<std::size_t>(height), 8,
            static_cast<std::size_t>(width) * 4u, colour_space,
            static_cast<CGBitmapInfo>(kCGImageAlphaPremultipliedLast) | kCGBitmapByteOrderDefault);
        CGColorSpaceRelease(colour_space);
        ok = context != nullptr && !stop();
        if (ok)
            CGContextDrawImage(context, CGRectMake(0, 0, width, height), image);
        if (context)
            CGContextRelease(context);
    }
    CGImageRelease(image);
    if (ok && stop())
        ok = false;
    if (!ok)
        out.clear();
    return ok;
}

} // namespace

bool decode_premultiplied(const std::vector<std::uint8_t>& encoded, int& width, int& height,
                          std::vector<std::uint8_t>& out) {
    return decode_checked(encoded, width, height, out, nullptr);
}

struct DecodeJob::State {
    std::mutex mutex;                       // held while `done` runs, so cancel() cannot return mid-callback
    std::atomic<bool> cancelled{false};
    std::function<void(DecodedImage&&)> done;
    std::vector<std::uint8_t> encoded;
};

void DecodeJob::cancel() {
    state_->cancelled.store(true, std::memory_order_release);
    std::lock_guard<std::mutex> lock(state_->mutex);
    state_->done = nullptr;
}

bool DecodeJob::cancelled() const {
    return state_->cancelled.load(std::memory_order_acquire);
}

std::shared_ptr<DecodeJob> decode_premultiplied_async(std::vector<std::uint8_t> encoded,
                                                      std::function<void(DecodedImage&&)> done) {
    auto job = std::make_shared<DecodeJob>();
    job->state_ = std::make_shared<DecodeJob::State>();
    job->state_->encoded = std::move(encoded);
    job->state_->done = std::move(done);
    auto state = job->state_;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        DecodedImage image;
        image.ok = decode_checked(state->encoded, image.width, image.height, image.pixels, &state->cancelled);
        std::lock_guard<std::mutex> lock(state->mutex);
        if (state->cancelled.load(std::memory_order_acquire) || !state->done)
            return;
        auto callback = std::move(state->done);
        state->done = nullptr;
        callback(std::move(image));
    });
    return job;
}

} // namespace vellum::rmlui::detail
