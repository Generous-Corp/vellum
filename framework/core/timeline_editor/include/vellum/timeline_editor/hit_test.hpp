#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <optional>
#include <span>

#include <vellum/timeline/types.hpp>

namespace vellum::timeline_editor {

struct ProjectedHitCandidate {
    timeline::ItemId item{};
    float left_px = 0.0f;
    float top_px = 0.0f;
    float right_px = 0.0f;
    float bottom_px = 0.0f;
    constexpr bool operator==(const ProjectedHitCandidate&) const = default;
};

enum class ProjectedHitRegion : std::uint8_t { Body, LeadingEdge, TrailingEdge };

struct ProjectedHit {
    timeline::ItemId item{};
    ProjectedHitRegion region = ProjectedHitRegion::Body;
    constexpr bool operator==(const ProjectedHit&) const = default;
};

namespace detail {
inline bool valid(const ProjectedHitCandidate& c) noexcept {
    return c.item.valid() && std::isfinite(c.left_px) && std::isfinite(c.top_px) &&
           std::isfinite(c.right_px) && std::isfinite(c.bottom_px) && c.left_px < c.right_px &&
           c.top_px < c.bottom_px;
}
inline bool expanded(float value, float start, float end, float tolerance) noexcept {
    return static_cast<double>(value) >= static_cast<double>(start) - tolerance &&
           static_cast<double>(value) < static_cast<double>(end) + tolerance;
}
inline bool inside(const ProjectedHitCandidate& c, float x, float y) noexcept {
    return x >= c.left_px && x < c.right_px && y >= c.top_px && y < c.bottom_px;
}
inline double distance(float value, float start, float end) noexcept {
    if (value < start) return static_cast<double>(start) - value;
    if (value >= end) return static_cast<double>(value) - end;
    return 0.0;
}
inline ProjectedHitRegion region(const ProjectedHitCandidate& c, float x, float tolerance) noexcept {
    if (x < c.left_px) return ProjectedHitRegion::LeadingEdge;
    if (x >= c.right_px) return ProjectedHitRegion::TrailingEdge;
    const auto width = static_cast<double>(c.right_px) - c.left_px;
    const auto edge_band = std::min(static_cast<double>(tolerance), width / 3.0);
    if (std::abs(static_cast<double>(x) - c.left_px) <= edge_band)
        return ProjectedHitRegion::LeadingEdge;
    if (std::abs(static_cast<double>(x) - c.right_px) <= edge_band)
        return ProjectedHitRegion::TrailingEdge;
    return ProjectedHitRegion::Body;
}
} // namespace detail

[[nodiscard]] inline std::optional<ProjectedHit>
hit_test_projected_items(std::span<const ProjectedHitCandidate> back_to_front, float x_px,
                         float y_px, float tolerance_px) noexcept {
    if (!std::isfinite(x_px) || !std::isfinite(y_px) || !std::isfinite(tolerance_px) ||
        tolerance_px < 0.0f)
        return std::nullopt;
    std::optional<ProjectedHit> best;
    auto best_distance_squared = std::numeric_limits<double>::infinity();
    auto best_contains = false;
    for (const auto& candidate : back_to_front) {
        if (!detail::valid(candidate) ||
            !detail::expanded(x_px, candidate.left_px, candidate.right_px, tolerance_px) ||
            !detail::expanded(y_px, candidate.top_px, candidate.bottom_px, tolerance_px))
            continue;
        const auto dx = detail::distance(x_px, candidate.left_px, candidate.right_px);
        const auto dy = detail::distance(y_px, candidate.top_px, candidate.bottom_px);
        const auto distance_squared = dx * dx + dy * dy;
        const auto contains = detail::inside(candidate, x_px, y_px);
        const auto tie = distance_squared == best_distance_squared;
        if (!best || distance_squared < best_distance_squared ||
            (tie && (contains && !best_contains || contains == best_contains))) {
            best_distance_squared = distance_squared;
            best_contains = contains;
            best = ProjectedHit{candidate.item, detail::region(candidate, x_px, tolerance_px)};
        }
    }
    return best;
}

} // namespace vellum::timeline_editor
