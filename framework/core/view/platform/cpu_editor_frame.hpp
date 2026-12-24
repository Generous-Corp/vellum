#pragma once

// The CPU path of an editor window: the scene drawn into memory with Skia's
// raster backend, for the platform to put on screen. Private to the platform
// editor hosts, which already build against Skia.

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <utility>
#include <vector>

#include <vellum/canvas/skia_canvas.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widgets.hpp>

#include "include/core/SkCanvas.h"
#include "include/core/SkColorSpace.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkSurface.h"

namespace vellum::view::detail {

enum class CpuPixelOrder { rgba, bgra };

/// Rows run from the top, with no padding between them. The size is in
/// physical pixels.
struct CpuEditorFrame {
    std::vector<uint8_t> pixels;
    uint32_t width = 0;
    uint32_t height = 0;
};

/// Draws a `width` by `height` pixel frame at `scale` pixels per logical unit.
/// `paint` must fill all of it: the memory is not cleared, so a frame passed in
/// again keeps its allocation. `layers` holds the cached layers and is best kept
/// from frame to frame.
///
/// `paint` may close the editor. Nothing passed in may therefore belong to it:
/// move a kept frame into a local, and back once the editor is known to be open.
inline bool paint_cpu_editor_frame(
    CpuEditorFrame& frame, uint32_t width, uint32_t height, float scale, CpuPixelOrder order,
    std::shared_ptr<canvas::SkiaCanvas::RetainedLayerStore> layers,
    const std::function<void(canvas::Canvas&)>& paint) {
    if (width == 0 || height == 0 || !(scale > 0.0f)) return false;
    const auto info = SkImageInfo::Make(
        static_cast<int>(width), static_cast<int>(height),
        order == CpuPixelOrder::bgra ? kBGRA_8888_SkColorType : kRGBA_8888_SkColorType,
        kPremul_SkAlphaType, SkColorSpace::MakeSRGB());
    frame.pixels.resize(info.computeMinByteSize());
    frame.width = width;
    frame.height = height;
    const auto surface = SkSurfaces::WrapPixels(info, frame.pixels.data(), info.minRowBytes());
    if (!surface) return false;
    SkCanvas* target = surface->getCanvas();
    target->scale(scale, scale);
    canvas::SkiaCanvas canvas(target, nullptr, std::move(layers));
    paint(canvas);
    // A layer that was not cacheable has been drawn by now; drop it.
    canvas.prune_abandoned_retained_layers();
    return true;
}

/// Tells the user of an editor that needs the GPU that it has none: a label in
/// the editor's own tree, which accessibility reads like any other.
class GpuUnavailableNotice {
public:
    void show(View& root) {
        if (label_ || !root.requires_gpu_host()) return;
        auto label = std::make_unique<Label>(
            "GPU unavailable: this editor needs the GPU and is shown without it.");
        label->set_position(View::Position::absolute);
        label->set_top(8);
        label->set_left(8);
        label_ = label.get();
        // add_child() hands the child back when it refuses it.
        if (root.add_child(std::move(label))) label_ = nullptr;
    }
    void hide(View& root) {
        if (View* label = std::exchange(label_, nullptr)) root.remove_child(label);
    }

private:
    View* label_ = nullptr;
};

}  // namespace vellum::view::detail
