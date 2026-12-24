#pragma once

/// The size and scale of a native window whose platform measures in physical
/// pixels, while the view tree, the host API and pointer positions are logical.
///
/// Every conversion between the two happens here. The native size is kept
/// exactly as the platform reported it: at 1.5x, windows 1000 and 1001 pixels
/// wide are both 667 logical units wide, and a surface sized from 667 would
/// leave the last pixel column unpainted.

#include <algorithm>
#include <cmath>
#include <cstdint>

#include <vellum/view/geometry.hpp>

namespace vellum::view {

class HostWindowScale {
public:
    HostWindowScale() = default;
    HostWindowScale(std::uint32_t width, std::uint32_t height, float scale) {
        set_scale(scale);
        set_logical_size(width, height);
    }

    /// Physical pixels per logical unit.
    float scale() const { return scale_; }
    std::uint32_t width() const { return width_; }
    std::uint32_t height() const { return height_; }
    std::uint32_t native_width() const { return native_width_; }
    std::uint32_t native_height() const { return native_height_; }

    /// The exact logical extent of the native window, for painting to its edge.
    float exact_width() const { return static_cast<float>(native_width_) / scale_; }
    float exact_height() const { return static_cast<float>(native_height_) / scale_; }

    /// The host was asked for a logical size; the native size follows from it.
    void set_logical_size(std::uint32_t width, std::uint32_t height) {
        width_ = width;
        height_ = height;
        native_width_ = to_native(width);
        native_height_ = to_native(height);
    }

    /// Keeps the logical size and derives a new native one. Returns false, and
    /// changes nothing, for the current scale or one that is not positive.
    bool set_scale(float scale) {
        if (!(scale > 0.0f) || !std::isfinite(scale) || scale == scale_) return false;
        scale_ = scale;
        set_logical_size(width_, height_);
        return true;
    }

    struct Change {
        bool native = false;
        bool logical = false;
    };

    /// The platform reported the window's native size. An empty size, as a
    /// minimized window reports, is ignored.
    Change note_native_size(std::uint32_t width, std::uint32_t height) {
        if (width == 0 || height == 0) return {};
        const std::uint32_t logical_width = to_logical_size(width);
        const std::uint32_t logical_height = to_logical_size(height);
        const Change change{width != native_width_ || height != native_height_,
                            logical_width != width_ || logical_height != height_};
        // At a scale below 1 several logical sizes share a native one. The
        // window that is already the right native size keeps the size asked for.
        if (!change.native) return {};
        native_width_ = width;
        native_height_ = height;
        width_ = logical_width;
        height_ = logical_height;
        return change;
    }

    /// A native position in the window, in logical units. Negative positions
    /// are kept, since a captured drag reports them.
    Point to_logical(int x, int y) const {
        return {static_cast<float>(x) / scale_, static_cast<float>(y) / scale_};
    }

private:
    std::uint32_t to_native(std::uint32_t logical) const {
        const double native = std::round(static_cast<double>(logical) * scale_);
        return static_cast<std::uint32_t>(std::max(1.0, native));
    }
    std::uint32_t to_logical_size(std::uint32_t native) const {
        const double logical = std::round(static_cast<double>(native) / scale_);
        return static_cast<std::uint32_t>(std::max(1.0, logical));
    }

    float scale_ = 1.0f;
    std::uint32_t width_ = 1;
    std::uint32_t height_ = 1;
    std::uint32_t native_width_ = 1;
    std::uint32_t native_height_ = 1;
};

}  // namespace vellum::view
