#pragma once
// The Metal renderer's image decode, internal to the module and declared here
// so its premultiplication can be tested directly.

#include <cstdint>
#include <functional>
#include <memory>
#include <vector>

namespace vellum::rmlui::detail {

// Decodes an encoded image (anything ImageIO reads) to premultiplied RGBA8,
// top row first. Premultiplication is round(c * a / 255), that is
// (c * a + 127) / 255 in integers: 0 at alpha 0, c at alpha 255. CoreGraphics
// does it when the image is drawn into a premultiplied RGBA8 bitmap;
// metal_image_decode_test.mm checks every (c, a) pair, so a change in
// CoreGraphics' rounding is caught.
bool decode_premultiplied(const std::vector<std::uint8_t>& encoded, int& width, int& height,
                          std::vector<std::uint8_t>& out);

struct DecodedImage {
    bool ok = false;
    int width = 0;
    int height = 0;
    std::vector<std::uint8_t> pixels;
};

// A decode running off the calling thread. The job owns a copy of the encoded
// bytes and captures nothing from its caller, so closing the owner while a
// decode runs cannot leave it reading freed memory.
class DecodeJob {
public:
    // After cancel() returns the completion callback has either already run to
    // the end or will never run, so the owner may be destroyed straight away.
    // It waits only for a callback that is mid-flight, never for the decode.
    // Do not call it from inside the completion callback. A cancelled decode stops at its next checkpoint (before the bitmap is
    // allocated, before the draw) and discards its pixels.
    void cancel();
    bool cancelled() const;

    struct State;

private:
    friend std::shared_ptr<DecodeJob> decode_premultiplied_async(std::vector<std::uint8_t>,
                                                                 std::function<void(DecodedImage&&)>);
    std::shared_ptr<State> state_;
};

// Starts decode_premultiplied on a background queue and returns at once.
// `done` runs on that queue, once, unless the job is cancelled first.
std::shared_ptr<DecodeJob> decode_premultiplied_async(std::vector<std::uint8_t> encoded,
                                                      std::function<void(DecodedImage&&)> done);

} // namespace vellum::rmlui::detail
