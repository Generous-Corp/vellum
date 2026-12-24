#pragma once

#include <vellum/graphics/paint_command.hpp>
#include <vellum/graphics/scene.hpp>

#include <cmath>
#include <compare>
#include <cstdint>
#include <set>
#include <string>

namespace vellum::graphics::capture_harness {

/// Where the damage of a swept frame starts: x for a vertical edge, else y.
struct Edge final {
    bool vertical = true;
    std::int32_t at = 0;
    auto operator<=>(const Edge&) const = default;
};

[[nodiscard]] inline std::string name_of(const Edge& edge) {
    return (edge.vertical ? "x=" : "y=") + std::to_string(edge.at);
}

/// `scene` covered in white, so every pixel its next frame leaves alone is
/// wrong. Another background would not do: changing it redraws the whole frame.
[[nodiscard]] inline Scene whited_out(Scene scene) {
    scene.root.children.push_back({.id = "white", .kind = SceneNode::Kind::rectangle,
                                   .bounds = {0.0F, 0.0F, scene.width, scene.height},
                                   .fill = Color::hex(0xFFFFFF)});
    return scene;
}

inline constexpr std::int32_t kSoftwareEdgeStep = 16;

/// How many edges `checked_edges` gave out in this process, and how many it left out.
struct EdgeTotals final {
    std::int64_t taken = 0;
    std::int64_t skipped = 0;
};
inline EdgeTotals edge_totals;

[[nodiscard]] inline std::string describe_edge_totals() {
    return "SWEEPS took " + std::to_string(edge_totals.taken) + " edges and skipped " +
           std::to_string(edge_totals.skipped);
}

/// The positions in [first, last) a damage edge takes across `scene`: all of
/// them on hardware. A software adapter is too slow for that, so it takes every
/// 16th, and those beside the bounds of anything drawn, where a cut is most
/// likely to show.
[[nodiscard]] inline std::set<Edge> checked_edges(const Scene& scene, float scale, bool vertical,
                                                  std::int32_t first, std::int32_t last,
                                                  bool software_adapter) {
    std::set<Edge> edges;
    const std::int32_t step = software_adapter ? kSoftwareEdgeStep : 1;
    for (std::int32_t edge = first; edge < last; edge += step) edges.insert({vertical, edge});
    if (!software_adapter) {
        edge_totals.taken += static_cast<std::int64_t>(edges.size());
        return edges;
    }
    for (const auto& command : make_paint_commands(scene)) {
        const auto& box = command.bounds;
        for (const Point corner : {Point{box.x, box.y}, Point{box.x + box.width, box.y},
                                   Point{box.x, box.y + box.height},
                                   Point{box.x + box.width, box.y + box.height}}) {
            const Point at = apply(command.transform, corner);
            const float position = (vertical ? at.x : at.y) * scale;
            if (!(position >= 0.0F && position <= static_cast<float>(last))) continue;
            const auto nearest = static_cast<std::int32_t>(std::lround(position));
            for (std::int32_t edge = nearest - 1; edge <= nearest + 1; ++edge) {
                if (edge >= first && edge < last) edges.insert({vertical, edge});
            }
        }
    }
    edge_totals.taken += static_cast<std::int64_t>(edges.size());
    edge_totals.skipped += last - first - static_cast<std::int64_t>(edges.size());
    return edges;
}

}  // namespace vellum::graphics::capture_harness
