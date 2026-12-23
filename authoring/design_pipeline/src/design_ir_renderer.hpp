#pragma once

#include <vellum/graphics/lowering_diagnostic.hpp>
#include <vellum/graphics/scene.hpp>

#include <optional>
#include <string_view>
#include <vector>

namespace vellum::graphics {

/// A document that is not a readable DesignIR document; always an error.
inline constexpr std::string_view kInvalidDesignIrCode = "VELLUM_INVALID_DESIGN_IR";
/// A layout value the solver replaces or ignores; a warning. The node is still
/// placed, but not where the document asks.
inline constexpr std::string_view kLayoutApproximatedCode = "VELLUM_LAYOUT_APPROXIMATED";

/// The size a document is lowered at, in scene units.
struct DesignIrSize final {
    float width = 0.0F;
    float height = 0.0F;
};

struct DesignIrLowering final {
    /// Absent when any diagnostic is an error.
    std::optional<Scene> scene;
    /// Everything the scene does not carry as authored, in document order.
    std::vector<LoweringDiagnostic> diagnostics;
};

/// Lowers a normalized DesignIR JSON document (`design-ir-v1.schema.json`, as
/// `normalizeImport` in packages/vellum-design-ir writes it) to a scene that
/// `make_paint_commands` accepts.
///
/// Boxes are placed by the framework's design importer, so flex, grid,
/// absolute positions, resize constraints and sizing modes mean what they mean
/// in a native import. Text is measured by the importer in the packaged font the
/// scene draws; a text node's bounds are its lines, which may start outside the
/// box the document gives it. Every field of the document is lowered, known to carry
/// no paint, or named by a diagnostic. A document with a colour or number that
/// is still a `{token}` reference is refused, never drawn with a default.
///
/// `size` lays the root out at another size than the document gives it. Flow
/// and grid layout is solved again. A child placed at an offset follows its
/// resize constraint: it keeps its distance to the edge or edges it is pinned
/// to, or to the centre, or scales with its parent. A size that is not positive
/// is refused.
[[nodiscard]] DesignIrLowering lower_design_ir_json(std::string_view json,
                                                   std::optional<DesignIrSize> size = std::nullopt);

}  // namespace vellum::graphics
