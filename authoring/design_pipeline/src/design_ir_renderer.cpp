#include "design_ir_renderer.hpp"

#include <vellum/graphics/limits.hpp>
#include <vellum/graphics/scene_acceptance.hpp>

#include <vellum/canvas/font_resolver.hpp>
#include <vellum/view/css_effect_parse.hpp>
#include <vellum/view/css_gradient.hpp>
#include <vellum/view/design_import.hpp>
#include <vellum/view/design_ir_io.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widgets.hpp>

#include "strict_json.hpp"

#include <algorithm>
#include <cctype>
#include <charconv>
#include <cmath>
#include <initializer_list>
#include <memory>
#include <numbers>
#include <regex>
#include <set>
#include <string>
#include <utility>

namespace vellum::graphics {
namespace {

using choc::value::Value;
using choc::value::ValueView;
using Severity = LoweringDiagnostic::Severity;
using Disposition = LoweringDiagnostic::Disposition;
using Names = std::initializer_list<std::string_view>;

constexpr std::string_view kSchema = "https://vellum.dev/schemas/design-ir/v1";
constexpr std::string_view kFigma = "dev.vellum.figma-plugin.v1";
constexpr float kPlacementTolerance = 0.5F;
constexpr std::size_t kMaxGridText = 512U;
constexpr std::size_t kMaxDesignIrBytes = 64U * 1024U * 1024U;

bool contains(Names names, std::string_view name) {
    return std::find(names.begin(), names.end(), name) != names.end();
}

/// The parser recurses per level and keeps an unknown escape's letter, so both
/// are settled before it runs. Empty when the text may be parsed.
std::string unreadable_reason(std::string_view text) {
    if (text.size() > kMaxDesignIrBytes) return "the document is too large";
    if (choc::text::findInvalidUTF8Data(text.data(), text.size()) != nullptr) {
        return "the document is not UTF-8";
    }
    std::size_t depth = 0;
    bool in_string = false;
    for (std::size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        if (c == '\0') return "the document holds a NUL byte";
        if (in_string) {
            if (c == '"') in_string = false;
            else if (static_cast<unsigned char>(c) < 0x20U) return "a string holds a raw control character";
            else if (c == '\\' && (++i == text.size() ||
                     std::string_view("\"\\/bfnrtu").find(text[i]) == std::string_view::npos)) {
                return "a string holds an unknown escape";
            }
        } else if (c == '"') {
            in_string = true;
        } else if (c == '{' || c == '[') {
            if (++depth > view::kMaxDesignIrJsonDepth) return "the document is nested too deeply";
        } else if ((c == '}' || c == ']') && depth > 0) {
            --depth;
        }
    }
    return {};
}

/// Whether every track of a grid template is one the solver lays out: a
/// number, `px`, `fr`, `auto`, or a `repeat()` of them. It skips the rest.
bool grid_template_supported(std::string_view text) {
    static const std::string track = R"((auto|\d+(\.\d+)?(px|fr)?))";
    static const std::string tracks = track + "( +" + track + ")*";
    static const std::string item = "(" + track + R"(|repeat\( *\d+ *, *)" + tracks + R"( *\)))";
    static const std::regex whole(item + "( +" + item + ")*");
    return text.size() <= kMaxGridText && std::regex_match(text.begin(), text.end(), whole);
}

/// `N`, `N / M` or `N / span S`. Any other placement is placed automatically.
bool grid_line_supported(std::string_view text) {
    static const std::regex whole(R"(\d+( */ *(span +)?\d+)?)");
    return text.size() <= kMaxGridText && std::regex_match(text.begin(), text.end(), whole);
}

std::string lowered(std::string_view text) {
    std::string out(text);
    for (auto& c : out) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return out;
}

/// The packaged family a CSS `font-family` entry names, spelled as the scene's
/// shaper knows it, or empty. The shaper skips any other spelling and family.
std::string_view packaged_family(std::string_view entry) {
    const auto name = lowered(canvas::parse_css_font_family(entry).name);
    if (contains({"inter", "sans-serif", "system-ui"}, name)) return "Inter";
    if (contains({"jetbrains mono", "monospace", "ui-monospace"}, name)) return "JetBrains Mono";
    for (const std::string_view family : {"Jost", "Noto Sans JP", "Noto Sans Arabic"}) {
        if (lowered(family) == name) return family;
    }
    return {};
}

/// Applies a CSS `text-transform` to ASCII letters. No character changes
/// length, so byte offsets into the text stay valid. The importer would write
/// "école" as "éCole"; here an accented letter starts its word too.
void transform_text(std::string& text, std::string_view transform) {
    bool starts_word = true;
    for (auto& c : text) {
        const auto byte = static_cast<unsigned char>(c);
        if (transform == "lowercase") c = static_cast<char>(std::tolower(byte));
        else if (transform == "uppercase" || starts_word) c = static_cast<char>(std::toupper(byte));
        starts_word = std::isspace(byte) != 0 || (starts_word && byte < 0x80U && std::isalpha(byte) == 0);
    }
}

/// One object of the document and the members read from it so far. Whatever is
/// never taken is reported by `Lowering::report_rest`, so a field nobody reads
/// cannot disappear.
class Fields final {
public:
    Fields(ValueView object, std::string path) : object_(std::move(object)), path_(std::move(path)) {}

    std::optional<ValueView> take(std::string_view name) {
        taken_.insert(std::string(name));
        if (!has(name)) return std::nullopt;
        return object_[std::string(name)];
    }
    void ignore(Names names) { for (const auto name : names) taken_.insert(std::string(name)); }
    bool has(std::string_view name) const {
        const std::string key(name);
        return object_.isObject() && object_.hasObjectMember(key) && !object_[key].isVoid();
    }
    std::string path(std::string_view name) const {
        return path_.empty() ? std::string(name) : path_ + "." + std::string(name);
    }
    std::vector<std::string> rest() const {
        std::vector<std::string> names;
        for (std::uint32_t i = 0; object_.isObject() && i < object_.size(); ++i) {
            const std::string name(object_.getObjectMemberAt(i).name);
            if (has(name) && !taken_.contains(name)) names.push_back(name);
        }
        return names;
    }

private:
    ValueView object_;
    std::string path_;
    std::set<std::string> taken_;
};

struct Plan final {
    SceneNode node;
    /// The node in the design importer's own vocabulary, for layout only.
    Value box = choc::value::createObject({});
    std::vector<Plan> children;
    std::optional<float> width;
    std::optional<float> height;
    float rotation = 0.0F;
    /// Text only: pixels between lines, the most lines drawn (zero for all),
    /// and whether text that does not fit ends in an ellipsis.
    float line_height = 0.0F;
    std::uint32_t max_lines = 0;
    bool ellipsis = false;
    bool ellipse = false;
    bool clips = false;
    bool in_grid = false;
    /// The resize constraint on each axis of a child taken out of flow, or empty.
    std::string pin_x;
    std::string pin_y;
};

class Lowering final {
public:
    DesignIrLowering run(std::string_view json, std::optional<DesignIrSize> size) {
        if (size && !(size->width > 0.0F && size->height > 0.0F && size->width <= kMaxFloat32 &&
                      size->height <= kMaxFloat32)) {
            return refuse_document("the requested size is not a positive width and height");
        }
        if (auto reason = unreadable_reason(json); !reason.empty()) return refuse_document(reason);
        const auto document = authoring::strict_json::parse_document(json);
        if (!document || !document->isObject()) return refuse_document("the document is not a JSON object");
        Fields top(*document, "");
        const auto schema = top.take("$schema");
        const auto version = top.take("schemaVersion");
        if (!schema || !schema->isString() || schema->getString() != kSchema || !version || !version->isInt() ||
            version->get<std::int64_t>() < 1 || version->get<std::int64_t>() > latest_design_ir_version()) {
            return refuse_document("$schema and schemaVersion do not name a DesignIR this build reads");
        }
        // Provenance, the importer's own findings and the token table. Token
        // references are refused where they are used.
        top.ignore({"compiler", "diagnostics", "lossReport", "tokens"});
        Fields origin = group(top, "source");
        Fields provenance = group(origin, "provenance");
        if (const auto fonts = provenance.take("fontFamilyAssets"); fonts && fonts->size() > 0) {
            report(kNodeContentDroppedCode, "", provenance.path("fontFamilyAssets"),
                   "the document's fonts are not loaded; text is drawn in packaged fonts");
        }
        if (const auto assets = top.take("assets"); assets && assets->size() > 0) {
            report(kNodeContentDroppedCode, "", "assets", "the document's assets are not loaded");
        }
        const auto root = top.take("root");
        report_rest("", top);
        if (!root || !root->isObject()) return refuse_document("root is not a node");
        auto plan = lower_node(*root, 0, nullptr);
        if (refused_) return {std::nullopt, std::move(diagnostics_)};
        if (!plan) return refuse_document("the root node is display: none");
        place(*plan, size);
        if (refused_) return {std::nullopt, std::move(diagnostics_)};
        Scene scene;
        scene.width = plan->node.bounds.width;
        scene.height = plan->node.bounds.height;
        scene.background = Color::rgba(0.0F, 0.0F, 0.0F, 0.0F);
        scene.root = std::move(plan->node);
        if (const auto acceptance = accept_scene(scene); !acceptance.accepted) {
            return refuse_document("the scene is refused: " + acceptance.reason);
        }
        return {std::move(scene), std::move(diagnostics_)};
    }

private:
    void report(std::string_view code, const std::string& node, std::string property,
                std::string message, Severity severity = Severity::warning,
                Disposition disposition = Disposition::unsupported) {
        refused_ = refused_ || severity == Severity::error;
        diagnostics_.push_back({severity, disposition, std::string(code), node,
                                std::move(property), std::move(message)});
    }
    void refuse(std::string message) {
        report(kInvalidDesignIrCode, id_, "", std::move(message), Severity::error);
    }
    DesignIrLowering refuse_document(std::string message) {
        id_.clear();
        refuse(std::move(message));
        return {std::nullopt, std::move(diagnostics_)};
    }
    void drop(const Fields& fields, std::string_view name, const std::string& why) {
        report(kStyleDroppedCode, id_, fields.path(name), why);
    }
    void report_rest(const std::string& node, const Fields& fields) {
        for (const auto& name : fields.rest()) {
            report(kStyleDroppedCode, node, fields.path(name), "the native renderer does not lower this field");
        }
    }
    /// A member object, empty when absent. A member of another type is refused.
    Fields group(Fields& parent, std::string_view name) {
        auto value = parent.take(name);
        if (value && !value->isObject()) {
            report(kInvalidDesignIrCode, id_, parent.path(name), "must be an object", Severity::error);
            value.reset();
        }
        return Fields(value.value_or(ValueView()), parent.path(name));
    }
    bool is_token(const Fields& fields, std::string_view name, const ValueView& value) {
        if (!value.isString() || !value.getString().starts_with('{')) return false;
        report(kInvalidTokenReferenceCode, id_, fields.path(name),
               "the token reference " + std::string(value.getString()) + " is not resolved", Severity::error);
        return true;
    }
    std::optional<std::string> text(Fields& fields, std::string_view name, bool content = false) {
        const auto value = fields.take(name);
        if (!value || (!content && is_token(fields, name, *value))) return std::nullopt;
        if (value->isString()) return std::string(value->getString());
        drop(fields, name, "must be a string");
        return std::nullopt;
    }
    std::optional<float> number(Fields& fields, std::string_view name, double minimum = 0.0,
                                double maximum = kMaxFloat32) {
        const auto value = fields.take(name);
        if (!value || is_token(fields, name, *value)) return std::nullopt;
        const double found = value->isInt() ? static_cast<double>(value->get<std::int64_t>())
                           : value->isFloat() ? value->get<double>() : std::nan("");
        if (found >= minimum && found <= maximum) return static_cast<float>(found);
        drop(fields, name, "must be a finite number in range");
        return std::nullopt;
    }
    std::optional<Color> color(Fields& fields, std::string_view name) {
        const auto value = text(fields, name);
        if (!value) return std::nullopt;
        if (view::css_color_syntax_supported(*value)) {
            const auto parsed = view::parse_css_color(*value);
            return Color::rgba(parsed.r, parsed.g, parsed.b, parsed.a);
        }
        drop(fields, name, "is not a colour the renderer reads");
        return std::nullopt;
    }

    /// Copies a string the solver honours. It takes any other as its default.
    template <typename Supported>
    void copy_text(Fields& from, Value& to, std::string_view name, Supported supported) {
        auto value = text(from, name);
        if (!value) return;
        std::replace(value->begin(), value->end(), '_', '-');
        if (supported(std::string_view(*value))) to.addMember(std::string(name), *value);
        else report(kLayoutApproximatedCode, id_, from.path(name), "the layout solver ignores " + *value);
    }
    void copy_number(Fields& from, Value& to, std::string_view name, std::string_view as = {}) {
        if (const auto value = number(from, name)) {
            to.addMember(std::string(as.empty() ? name : as), static_cast<double>(*value));
        }
    }

    /// The importer takes a track template as a grid whatever `display` says.
    static bool is_grid(const ValueView& layout) {
        return layout.hasObjectMember("gridTemplateColumns") || layout.hasObjectMember("gridTemplateRows") ||
               (layout.hasObjectMember("display") && layout["display"].getString() == "grid");
    }

    /// Reads `properties.layout`, or the exporter's fields normalization keeps aside.
    void lower_layout(Fields& fields, Value& layout) {
        copy_text(fields, layout, "display", [](auto v) { return v == "flex" || v == "grid"; });
        copy_text(fields, layout, "direction", [](auto v) { return v == "row" || v == "column"; });
        for (const auto name : {"align", "justify"}) {
            copy_text(fields, layout, name, [name](std::string_view v) {
                return contains({"center", "flex-start", "start", "flex-end", "end", "stretch"}, v) ||
                       (std::string_view(name) == "justify" && contains({"space-between", "space-around"}, v));
            });
        }
        copy_text(fields, layout, "alignSelf", [](auto v) {
            return contains({"auto", "center", "flex-start", "start", "flex-end", "end", "stretch", "baseline"}, v);
        });
        copy_text(fields, layout, "alignContent", [](auto v) {
            return contains({"center", "flex-start", "start", "flex-end", "end", "stretch",
                             "space-between", "space-around", "space-evenly"}, v);
        });
        for (const auto name : {"width_mode", "height_mode"}) {
            copy_text(fields, layout, name, [](auto v) { return contains({"fixed", "hug", "auto", "fill"}, v); });
        }
        for (const auto name : {"gridTemplateColumns", "gridTemplateRows"}) {
            copy_text(fields, layout, name, grid_template_supported);
        }
        for (const auto name : {"gridColumn", "gridRow"}) copy_text(fields, layout, name, grid_line_supported);
        for (const auto name : {"gap", "rowGap", "columnGap", "flexGrow", "flexShrink", "aspectRatio",
                                "paddingTop", "paddingRight", "paddingBottom", "paddingLeft",
                                "marginTop", "marginRight", "marginBottom", "marginLeft"}) {
            copy_number(fields, layout, name);
        }
        if (const auto wrap = fields.take("wrap"); wrap && wrap->isBool()) layout.addMember("wrap", *wrap);
        else if (wrap) drop(fields, "wrap", "must be a boolean");
        if (const auto order = fields.take("order"); order && order->isInt()) layout.addMember("order", *order);
        else if (order) drop(fields, "order", "must be an integer");
        if (const auto padding = fields.take("padding"); padding && padding->isObject()) {
            Fields sides(*padding, fields.path("padding"));
            for (const auto& [side, as] : {std::pair{"top", "paddingTop"}, {"right", "paddingRight"},
                                           {"bottom", "paddingBottom"}, {"left", "paddingLeft"}}) {
                copy_number(sides, layout, side, as);
            }
            report_rest(id_, sides);
        } else if (padding) {
            copy_number(fields, layout, "padding");
        }
    }

    void check_grid(const Value& layout, bool in_grid) {
        const auto ignored = [&](bool applies, Names names, const char* why) {
            for (const auto name : names) {
                if (applies && layout.hasObjectMember(name)) report(kLayoutApproximatedCode, id_, std::string(name), why);
            }
        };
        ignored(is_grid(layout), {"align", "justify", "alignContent", "wrap", "direction"},
                "a grid stretches its children over their cells");
        ignored(in_grid, {"alignSelf", "flexGrow", "flexShrink", "aspectRatio", "order", "marginTop",
                          "marginRight", "marginBottom", "marginLeft"}, "a grid child fills its cell");
    }

    std::optional<Plan> lower_node(const ValueView& value, std::size_t depth, const Plan* parent) {
        if (depth > kMaxDesignDepth || ++count_ > kMaxDesignNodes) {
            refuse("the node tree is too large");
            return std::nullopt;
        }
        Fields fields(value, "");
        const auto id = fields.take("id");
        if (!id || !id->isString() || !ids_.insert(std::string(id->getString())).second) {
            refuse("a node has no id of its own");
            return std::nullopt;
        }
        id_ = std::string(id->getString());
        fields.ignore({"identity", "name", "role"});
        const auto kind = text(fields, "kind").value_or("");
        Fields properties = group(fields, "properties");
        Fields layout = group(properties, "layout");
        if (layout.has("display") && layout.take("display")->isString() &&
            layout.take("display")->getString() == "none") return std::nullopt;

        Plan plan;
        plan.node.id = id_;
        plan.node.kind = SceneNode::Kind::rectangle;
        const bool is_text = kind == "text";
        Value box_layout = choc::value::createObject({});
        Value style = choc::value::createObject({});

        Fields extensions = group(fields, "extensions");
        Fields figma = group(extensions, kFigma);
        Fields aside = group(figma, "unmaterialized");
        Fields aside_layout = group(aside, "layout");
        Fields aside_style = group(aside, "style");
        Fields attributes = group(aside, "attributes");
        Fields source = group(figma, "sourceFields");
        Fields scene_facts = group(figma, "figma");
        plan.in_grid = parent != nullptr && is_grid(parent->box["layout"]);
        lower_layout(layout, box_layout);
        lower_layout(aside_layout, box_layout);
        check_grid(box_layout, plan.in_grid);
        lower_geometry(layout, aside_style, source, plan, style, parent != nullptr);
        check_figma_facts(figma, scene_facts);
        const auto source_kind = text(figma, "sourceKind").value_or("");
        plan.ellipse = source_kind == "ellipse";

        Fields paint = group(properties, "paint");
        lower_paint(paint, plan, style, is_text);
        Fields type = group(properties, "text");
        const auto content = text(fields, "text", true);
        if (is_text) lower_text(type, aside_style, attributes, source, content.value_or(""), plan, style);

        // Normalization keeps a source node it cannot carry as a plain view.
        const std::string drawn = fields.has("plot") ? std::string("plot") : kind == "view" ? source_kind : kind;
        if (contains({"image", "input", "canvas", "path", "vector", "text-run", "plot"}, drawn)) {
            report(kNodeContentDroppedCode, id_, "kind", "only the box of a " + drawn + " is drawn");
        } else if (!contains({"view", "button", "text"}, kind)) {
            report(kUnknownNodeTypeCode, id_, "kind", "unknown node kind " + kind, Severity::error);
        }

        if (!is_text && content && !content->empty()) {
            report(kNodeContentDroppedCode, id_, "text", "a " + kind + " draws no text");
        }
        for (Fields* seen : {&layout, &paint, &type, &aside_layout, &aside_style, &attributes, &source,
                             &scene_facts, &aside, &figma, &extensions, &properties}) {
            report_rest(id_, *seen);
        }
        const auto authored = fields.take("children");
        report_rest(id_, fields);

        if (!plan.box.hasObjectMember("type")) plan.box.addMember("type", std::string("frame"));
        plan.box.addMember("audio_widget", std::string("none"));
        plan.box.addMember("layout", box_layout);
        plan.box.addMember("style", style);
        if (authored && !authored->isArray()) {
            refuse("a node's children are not an array");
        } else if (authored && is_text && authored->size() > 0) {
            report(kNodeContentDroppedCode, id_, "children", "a text node's children are not drawn");
        } else if (authored) {
            for (std::uint32_t i = 0; i < authored->size() && !refused_; ++i) {
                if (auto child = lower_node((*authored)[i], depth + 1, &plan)) plan.children.push_back(std::move(*child));
            }
        }
        Value boxes = choc::value::createEmptyArray();
        for (const auto& child : plan.children) boxes.addArrayElement(child.box);
        plan.box.addMember("children", boxes);
        return plan;
    }

    void lower_geometry(Fields& layout, Fields& aside, Fields& source, Plan& plan, Value& style, bool has_parent) {
        plan.width = number(layout, "width");
        plan.height = number(layout, "height");
        if (plan.width) style.addMember("width", static_cast<double>(*plan.width));
        if (plan.height) style.addMember("height", static_cast<double>(*plan.height));
        for (const auto name : {"min_width", "min_height", "max_width", "max_height"}) {
            copy_number(aside, style, name);
        }
        auto position = text(aside, "position");
        const std::pair<const char*, const char*> edges[] = {{"x", "left"}, {"y", "top"}};
        for (const auto& [name, edge] : edges) {
            const auto offset = number(layout, name, -kMaxFloat32);
            if (!offset) continue;
            if (has_parent) {
                // Producers write an offset only for a child taken out of flow.
                if (!position) position = "absolute";
                style.addMember(edge, static_cast<double>(*offset));
            } else if (*offset != 0.0F) {
                report(kLayoutApproximatedCode, id_, layout.path(name), "the root is drawn at the scene's origin",
                       Severity::info, Disposition::lowered);
            }
        }
        for (const auto edge : {"right", "bottom"}) {
            const auto offset = number(aside, edge, -kMaxFloat32);
            if (offset && has_parent) style.addMember(edge, static_cast<double>(*offset));
            else if (offset) report(kLayoutApproximatedCode, id_, aside.path(edge), "the root has no parent edge");
        }
        if (position && !contains({"static", "relative", "absolute"}, *position)) {
            report(kLayoutApproximatedCode, id_, aside.path("position"), *position + " does not track scrolling");
        }
        if (position && *position == "absolute" && plan.in_grid) {
            report(kLayoutApproximatedCode, id_, aside.path("position"), "a grid places every child in a cell");
        }
        if (position && has_parent) style.addMember("position", *position);

        Fields constraints = group(source, "constraints");
        Value kept = choc::value::createObject({});
        const auto known = [](auto v) { return contains({"MIN", "MAX", "CENTER", "STRETCH", "SCALE"}, v); };
        const bool absolute = position && *position == "absolute";
        const std::pair<const char*, bool> axes[] = {{"horizontal", plan.width.has_value()},
                                                     {"vertical", plan.height.has_value()}};
        for (const auto& [axis, sized] : axes) {
            if (absolute) {
                const auto pinned = text(constraints, axis);
                // `pin` applies the constraint when the parent's size changes.
                if (!plan.in_grid) (std::string_view(axis) == "horizontal" ? plan.pin_x : plan.pin_y) = pinned.value_or("");
                // The importer would stretch to the whole parent. The captured
                // rectangle already meets the constraint at the design's own size.
                if (sized && pinned == "STRETCH") continue;
            }
            copy_text(constraints, kept, axis, known);
        }
        report_rest(id_, constraints);
        if (kept.size() > 0) plan.box.addMember("constraints", kept);
    }

    void check_figma_facts(Fields& figma, Fields& facts) {
        // Identity and geometry the normalized properties already carry.
        facts.ignore({"parent_id", "z_order", "absolute_transform", "locked", "component_key",
                      "component_set_name", "main_component_id", "main_component_name", "remote_library",
                      "library_version", "component_properties", "variant_properties", "bound_variables"});
        for (const auto& [fields, name] : {std::pair{&figma, "audioWidgetSentinel"}, {&facts, "library_widget_kind"}}) {
            if (const auto widget = text(*fields, name); widget && *widget != "none") {
                report(kNodeContentDroppedCode, id_, fields->path(name), "the " + *widget + " control is not drawn");
            }
        }
        if (const auto visible = facts.take("visible"); visible && !(visible->isBool() && visible->getBool())) {
            drop(facts, "visible", "a hidden layer is drawn");
        }
        if (const auto blend = text(facts, "blend_mode"); blend && !contains({"NORMAL", "PASS_THROUGH"}, *blend)) {
            drop(facts, "blend_mode", "the layer is drawn without its blend mode");
        }
    }

    void lower_paint(Fields& paint, Plan& plan, Value& style, bool is_text) {
        auto& node = plan.node;
        if (const auto overflow = text(paint, "overflow"); overflow && *overflow != "visible") {
            plan.clips = contains({"hidden", "clip", "scroll", "auto"}, *overflow);
            if (plan.clips) style.addMember("overflow", *overflow);
            else drop(paint, "overflow", "is not an overflow mode");
            if (*overflow == "scroll" || *overflow == "auto") drop(paint, "overflow", "clipped, but does not scroll");
        }
        if (const auto transform = text(paint, "transform"); transform && !view::css_keyword_is_none(*transform)) {
            const auto degrees = view::css_transform_rotation(*transform);
            if (degrees && std::isfinite(*degrees)) plan.rotation = *degrees;
            else drop(paint, "transform", "only rotate() is lowered");
        }
        // A text node's fill is its glyph colour, so its box has no paint.
        if (is_text) return;
        if (const auto fill = color(paint, "backgroundColor")) node.fill = *fill;
        const float radius = number(paint, "borderRadius").value_or(0.0F);
        if (!plan.ellipse) node.corner_radius = radius;
        // Normalization gives an ellipse half its shorter side as a radius.
        else if (radius != std::min(plan.width.value_or(0.0F), plan.height.value_or(0.0F)) * 0.5F) {
            drop(paint, "borderRadius", "an ellipse has no corner radius");
        }
    }

    /// The first packaged family of a CSS list, or Inter.
    std::string drawn_family(const Fields& from, std::string_view list) {
        const auto entries = canvas::split_css_font_family_list(list);
        for (const auto& entry : entries) {
            const auto family = packaged_family(entry);
            if (family.empty()) continue;
            if (&entry != &entries.front()) report_family(from, entries.front(), family);
            return std::string(family);
        }
        report_family(from, list, "Inter");
        return "Inter";
    }
    void report_family(const Fields& from, std::string_view wanted, std::string_view drawn) {
        report(kStyleDroppedCode, id_, from.path("fontFamily"),
               std::string(wanted) + " is not packaged; the text is drawn in " + std::string(drawn));
    }

    /// The typography a text node and each of its runs spell alike.
    void lower_type(Fields& from, TextRun& run) {
        auto& style = run.style;
        const auto family = text(from, "fontFamily");
        const auto weight = number(from, "fontWeight", 1.0, 1000.0);
        if (family) style.font_family = drawn_family(from, *family);
        if (weight) style.font_weight = static_cast<int>(*weight);
        // Noto Sans JP is a variable font, drawn at its default, thin weight.
        const bool has_face = style.font_weight == (style.font_family == "Noto Sans JP" ? 100 : 400) ||
            (style.font_family == "Jost" && (style.font_weight == 500 || style.font_weight == 600 ||
                                             style.font_weight == 700));
        if ((family || weight) && !has_face) {
            report(kStyleDroppedCode, id_, from.path("fontWeight"), "no packaged " + style.font_family +
                   " face has this weight; the nearest is drawn", Severity::info, Disposition::lowered);
        }
        style.font_size = number(from, "fontSize").value_or(style.font_size);
        style.letter_spacing = number(from, "letterSpacing", -kMaxFloat32).value_or(style.letter_spacing);
        if (const auto ink = color(from, "color")) {
            style.color = *ink;
            run.inherits_color = false;
        }
        if (const auto slant = text(from, "fontStyle"); slant && *slant != "normal") {
            drop(from, "fontStyle", "the text is drawn upright");
        }
    }
    void lower_decoration(Fields& from, std::string_view name, TextStyle& style) {
        const auto value = text(from, name);
        if (!value) return;
        style.underline = value->find("underline") != std::string::npos;
        style.strikethrough = value->find("line-through") != std::string::npos;
        const bool drawn = style.underline || style.strikethrough || *value == "none";
        if (!drawn || value->find("overline") != std::string::npos) drop(from, name, *value + " is not drawn in full");
    }

    /// Splits `content` at the styled ranges, whose offsets count UTF-8 bytes.
    /// As in the importer, the earlier of two overlapping ranges wins and an
    /// offset inside a character moves past it.
    std::vector<TextRun> lower_runs(Fields& source, const std::string& content, const TextStyle& base) {
        const auto listed = source.take("runs");
        if (!listed) return {};
        if (!listed->isArray()) {
            drop(source, "runs", "must be an array");
            return {};
        }
        struct Range final { std::size_t start, end; TextRun run; std::string path; };
        std::vector<Range> ranges;
        for (std::uint32_t i = 0; i < listed->size(); ++i) {
            const auto path = source.path("runs") + "[" + std::to_string(i) + "]";
            if (!(*listed)[i].isObject()) {
                report(kStyleDroppedCode, id_, path, "must be an object");
                continue;
            }
            Fields fields((*listed)[i], path);
            const auto start = number(fields, "start", 0.0, kMaxDesignIrBytes);
            const auto end = number(fields, "end", 0.0, kMaxDesignIrBytes);
            TextRun run{.style = base};
            lower_type(fields, run);
            lower_decoration(fields, "textDecoration", run.style);
            if (const auto italic = fields.take("italic"); italic && !(italic->isBool() && !italic->getBool())) {
                drop(fields, "italic", "the text is drawn upright");
            }
            report_rest(id_, fields);
            if (start && end && *start < *end && *start < static_cast<float>(content.size())) {
                ranges.push_back({static_cast<std::size_t>(*start), static_cast<std::size_t>(*end),
                                  std::move(run), path});
            } else {
                report(kStyleDroppedCode, id_, path, "the range covers no text");
            }
        }
        std::stable_sort(ranges.begin(), ranges.end(), [](const auto& a, const auto& b) { return a.start < b.start; });
        const auto snap = [&](std::size_t at) {
            at = std::min(at, content.size());
            while (at < content.size() && (static_cast<unsigned char>(content[at]) & 0xC0U) == 0x80U) ++at;
            return at;
        };
        std::vector<TextRun> runs;
        std::size_t cursor = 0;
        const auto append = [&](std::size_t end, TextRun run) {
            if (end <= cursor) return;
            run.text = content.substr(cursor, end - cursor);
            runs.push_back(std::move(run));
            cursor = end;
        };
        for (auto& range : ranges) {
            const auto start = std::max(cursor, snap(range.start));
            const auto end = std::max(start, snap(range.end));
            if (start != range.start || end != range.end) {
                report(kStyleDroppedCode, id_, range.path, "the range is drawn over bytes " +
                       std::to_string(start) + " to " + std::to_string(end));
            }
            append(start, {.style = base});
            append(end, std::move(range.run));
        }
        if (cursor > 0) append(content.size(), {.style = base});
        return runs;
    }

    /// Reads a text node and writes what the scene will draw into its box, so
    /// the importer measures that and not what the document asked for.
    void lower_text(Fields& type, Fields& aside, Fields& attributes, Fields& source, std::string content,
                    Plan& plan, Value& style) {
        auto& node = plan.node;
        TextRun base;
        lower_type(type, base);
        lower_decoration(aside, "text_decoration", base.style);
        if (const auto transform = text(aside, "text_transform"); transform && *transform != "none") {
            if (contains({"uppercase", "lowercase", "capitalize"}, *transform)) transform_text(content, *transform);
            else drop(aside, "text_transform", *transform + " is not a transform the renderer applies");
        }
        auto space = text(aside, "white_space");
        if (space && !contains({"normal", "nowrap", "pre", "pre-wrap", "pre-line", "break-spaces"}, *space)) {
            drop(aside, "white_space", *space + " is not a white-space mode");
            space.reset();
        }
        if (space == "nowrap") std::replace(content.begin(), content.end(), '\n', ' ');
        // Without a mode the importer would measure a line break as a glyph.
        else if (!space && content.find('\n') != std::string::npos) space = "pre";
        if (space) style.addMember("white_space", *space);
        lower_line_limits(aside, attributes, plan);

        node.kind = SceneNode::Kind::text;
        node.text = content;
        node.fill = base.style.color;
        node.font_family = base.style.font_family;
        node.font_size = base.style.font_size;
        node.font_weight = base.style.font_weight;
        node.letter_spacing = base.style.letter_spacing;
        node.underline = base.style.underline;
        node.strikethrough = base.style.strikethrough;
        node.text_runs = lower_runs(source, content, base.style);

        const auto describe = [](Value& to, const TextStyle& from, Names names) {
            const auto name = names.begin();
            to.addMember(std::string(name[0]), from.font_family);
            to.addMember(std::string(name[1]), static_cast<double>(from.font_size));
            to.addMember(std::string(name[2]), static_cast<std::int64_t>(from.font_weight));
            to.addMember(std::string(name[3]), static_cast<double>(from.letter_spacing));
        };
        plan.box.addMember("type", std::string("text"));
        plan.box.addMember("content", content);
        describe(style, base.style, {"font_family", "font_size", "font_weight", "letter_spacing"});
        Value runs = choc::value::createEmptyArray();
        std::int64_t offset = 0;
        for (const auto& run : node.text_runs) {
            Value range = choc::value::createObject({});
            range.addMember("start", offset);
            offset += static_cast<std::int64_t>(run.text.size());
            range.addMember("end", offset);
            describe(range, run.style, {"fontFamily", "fontSize", "fontWeight", "letterSpacing"});
            runs.addArrayElement(range);
        }
        plan.box.addMember("runs", runs);
        if (plan.line_height > 0.0F) style.addMember("line_height", static_cast<double>(plan.line_height));
        const auto aligned = [&](std::string_view name, std::string_view as, Names known) {
            const auto value = text(type, name);
            if (value && contains(known, *value)) style.addMember(std::string(as), *value);
            else if (value) drop(type, name, *value + " is not an alignment the renderer applies");
        };
        aligned("textAlign", "text_align", {"left", "start", "center", "right", "end", "justify"});
        aligned("verticalAlign", "vertical_align", {"top", "middle", "bottom"});
    }

    /// Pulp keeps the exporter's line limits as attributes and draws every
    /// line. The scene can honour them, so they are lowered here.
    void lower_line_limits(Fields& aside, Fields& attributes, Plan& plan) {
        plan.line_height = number(aside, "line_height").value_or(0.0F);
        if (const auto overflow = text(aside, "text_overflow")) {
            plan.ellipsis = *overflow == "ellipsis";
            if (!plan.ellipsis && *overflow != "clip") drop(aside, "text_overflow", *overflow + " is not applied");
        }
        if (const auto cut = text(attributes, "figma:text_truncation"); cut && *cut != "disabled") {
            if (*cut == "ending") plan.ellipsis = true;
            else drop(attributes, "figma:text_truncation", *cut + " is not a truncation mode");
        }
        if (const auto lines = text(attributes, "figma:max_lines")) {
            const auto* end = lines->data() + lines->size();
            const auto parsed = std::from_chars(lines->data(), end, plan.max_lines);
            if (parsed.ec != std::errc{} || parsed.ptr != end || plan.max_lines == 0U) {
                plan.max_lines = 0;
                drop(attributes, "figma:max_lines", *lines + " is not a number of lines");
            }
        }
        // The captured box already has the size this mode gave it.
        if (const auto mode = text(attributes, "figma:text_auto_resize");
            mode && !contains({"none", "height", "width_and_height", "truncate"}, *mode)) {
            drop(attributes, "figma:text_auto_resize", *mode + " is not a resize mode");
        }
    }

    /// Lays the paragraph out over the lines the solved label has, and moves
    /// the node from its box to where the first of them starts. A scene draws
    /// text from the top of its node and wraps it at the node's width. Returns
    /// where the box's origin is from the node's.
    Point place_text(const view::Label& label, Plan& plan) {
        auto& node = plan.node;
        const auto box = node.bounds;
        const bool wraps = label.soft_wraps();
        float largest = node.text_runs.empty() ? node.font_size : 0.0F;
        float smallest = kMaxFloat32;
        for (const auto& run : node.text_runs) {
            largest = std::max(largest, run.style.font_size);
            smallest = std::min(smallest, run.style.font_size);
        }
        largest = std::max(largest, 1.0F);
        const auto breaks = std::count(node.text.begin(), node.text.end(), '\n') - (node.text.ends_with('\n') ? 1 : 0);
        const float own_lines = wraps ? static_cast<float>(breaks + 1) : 1.0F;
        // What the label's wrapped, wrapped rich and single lines measure.
        float line = plan.line_height;
        if (line <= 0.0F && wraps && node.text_runs.empty()) line = largest * (largest < 12.0F ? 1.6F : 1.4F);
        else if (line <= 0.0F) line = label.intrinsic_height() / own_lines;
        line = std::max(line, 1.0F);
        float block = wraps ? label.measured_height(box.width) : line;
        const auto lines = std::max(1.0F, std::round(block / line));

        TextLayout layout{.line_height = line / largest};
        if (label.text_align() == view::LabelAlign::center) layout.align = TextAlign::center;
        else if (label.text_align() == view::LabelAlign::right) layout.align = TextAlign::end;
        else if (label.text_align() == view::LabelAlign::justify && wraps) layout.align = TextAlign::justify;
        const auto approximate = [&](const char* property, const char* why) {
            report(kLayoutApproximatedCode, node.id, property, why, Severity::warning, Disposition::lowered);
        };
        if (lines > 1.0F && smallest < largest) {
            approximate("runs", "a line of smaller text is set closer than the others");
        }
        if (wraps || node.text.empty()) {
            layout.max_lines = plan.max_lines;
            layout.ellipsis = plan.ellipsis && plan.max_lines > 0U;
        }
        if (node.text.empty()) {
            // Nothing to place, but text set later has its style.
            node.text_layout = layout;
            return {};
        }
        const float width = label.max_content_width();
        if (wraps) {
            if (plan.ellipsis && !layout.ellipsis) approximate("ellipsis", "wrapped text without a line limit is not cut");
            if (plan.max_lines > 0U && lines > static_cast<float>(plan.max_lines)) {
                block = line * static_cast<float>(plan.max_lines);
                if (!plan.height) approximate("figma:max_lines", "the box has room for the lines that are cut");
            }
        } else if (plan.ellipsis && width > box.width) {
            layout.max_lines = 1U;
            layout.ellipsis = true;
        }
        if (const float room = width * 1.25F + largest; lines <= own_lines && !layout.ellipsis && room > box.width) {
            // The scene's shaper may measure a little wider than the importer's.
            // A line that fits has to stay whole, so it gets room on its loose
            // sides.
            const float spare = room - box.width;
            node.bounds.width = room;
            if (layout.align == TextAlign::center) node.bounds.x -= spare * 0.5F;
            else if (layout.align == TextAlign::end) node.bounds.x -= spare;
        }
        const float slack = box.height - block;
        if (label.vertical_align() == canvas::TextVerticalAlign::center) node.bounds.y += slack * 0.5F;
        else if (label.vertical_align() == canvas::TextVerticalAlign::bottom) node.bounds.y += slack;
        node.bounds.height = block;
        node.text_layout = layout;
        return {box.x - node.bounds.x, box.y - node.bounds.y};
    }

    /// Anchors one axis of a child to the parent it was solved in, so that
    /// solving again at another size keeps its resize constraint. `at` and
    /// `extent` are the child's, `whole` the parent's.
    struct Axis final {
        float at, extent, whole;
        view::Dimension& margin_start;
        view::Dimension& margin_end;
        float& own_start;
        float& own_end;
        view::Dimension& size;
    };
    template <typename Start, typename End>
    static void pin(const std::string& constraint, const Axis& axis, Start set_start, End set_end) {
        if (axis.whole <= 0.0F || !contains({"MAX", "CENTER", "STRETCH", "SCALE"}, constraint)) return;
        const auto percent = view::DimensionUnit::percent;
        // The importer expresses a constraint as automatic margins.
        axis.margin_start = axis.margin_end = {0.0F, view::DimensionUnit::px};
        axis.own_start = axis.own_end = 0.0F;
        if (constraint == "STRETCH") {
            set_start(axis.at, view::DimensionUnit::px);
            set_end(axis.whole - axis.at - axis.extent, view::DimensionUnit::px);
            axis.size = {0.0F, view::DimensionUnit::auto_};
        } else if (constraint == "SCALE") {
            set_start(axis.at / axis.whole * 100.0F, percent);
            axis.size = {axis.extent / axis.whole * 100.0F, percent};
        } else {
            const float anchor = constraint == "MAX" ? 1.0F : 0.5F;
            set_start(anchor * 100.0F, percent);
            axis.margin_start.value = axis.at - axis.whole * anchor;
        }
    }
    static void pin_children(view::View& solved, const Plan& plan) {
        const auto whole = solved.bounds();
        for (std::size_t i = 0; i < std::min(solved.child_count(), plan.children.size()); ++i) {
            auto& child = *solved.child_at(i);
            const auto box = child.bounds();
            auto& flex = child.flex();
            pin(plan.children[i].pin_x,
                {box.x, box.width, whole.width, flex.dim_margin_left, flex.dim_margin_right, flex.margin_left,
                 flex.margin_right, flex.dim_width},
                [&](float v, view::DimensionUnit unit) { child.set_left(v, unit); },
                [&](float v, view::DimensionUnit unit) { child.set_right(v, unit); });
            pin(plan.children[i].pin_y,
                {box.y, box.height, whole.height, flex.dim_margin_top, flex.dim_margin_bottom, flex.margin_top,
                 flex.margin_bottom, flex.dim_height},
                [&](float v, view::DimensionUnit unit) { child.set_top(v, unit); },
                [&](float v, view::DimensionUnit unit) { child.set_bottom(v, unit); });
            pin_children(child, plan.children[i]);
        }
    }

    /// Solves the boxes with the design importer and copies them back. At
    /// another size it solves the design's own first, which is what the
    /// constraints are measured in.
    void place(Plan& root, const std::optional<DesignIrSize>& size) {
        const DesignIrSize own{root.width.value_or(size ? size->width : 800.0F),
                               root.height.value_or(size ? size->height : 600.0F)};
        if (!size && (!root.width || !root.height)) {
            report(kLayoutApproximatedCode, root.node.id, "properties.layout",
                   "a root without a size is laid out at 800 by 600");
        }
        std::vector<view::ImportDiagnostic> findings;
        view::NativeMaterializeOptions options;
        options.apply_token_theme = false;
        options.diagnostics_out = &findings;
        const auto boxes = view::parse_design_ir_json(choc::json::toString(root.box));
        const auto tree = view::build_native_view_tree(boxes, boxes.asset_manifest, options);
        for (const auto& finding : findings) {
            if (finding.severity == view::ImportDiagnosticSeverity::info) continue;
            const bool failed = finding.severity == view::ImportDiagnosticSeverity::error;
            report(failed ? kInvalidDesignIrCode : kLayoutApproximatedCode, root.node.id, finding.path,
                   finding.code + ": " + finding.message, failed ? Severity::error : Severity::warning);
        }
        if (refused_) return;
        tree->set_bounds({0.0F, 0.0F, own.width, own.height});
        tree->layout_children();
        if (size && (size->width != own.width || size->height != own.height)) {
            pin_children(*tree, root);
            tree->set_bounds({0.0F, 0.0F, size->width, size->height});
            // The solver takes the root's own size and limits over its bounds.
            auto& flex = tree->flex();
            const auto outside = [](float v, float least, float most) { return v < least || (most > 0.0F && v > most); };
            if (outside(size->width, flex.min_width, flex.max_width) ||
                outside(size->height, flex.min_height, flex.max_height)) {
                report(kLayoutApproximatedCode, root.node.id, "properties.layout",
                       "the requested size is outside the root's own limits");
            }
            flex.min_width = flex.min_height = flex.max_width = flex.max_height = 0.0F;
            flex.preferred_width = size->width;
            flex.preferred_height = size->height;
            flex.dim_width = flex.dim_height = {};
            tree->layout_children();
        }
        copy_boxes(*tree, root);
    }

    void copy_boxes(const view::View& solved, Plan& plan) {
        auto& node = plan.node;
        const auto box = solved.bounds();
        const float cx = box.width * 0.5F;
        const float cy = box.height * 0.5F;
        node.bounds = {box.x, box.y, box.width, box.height};
        Point origin;
        if (node.kind == SceneNode::Kind::text) {
            const auto* label = dynamic_cast<const view::Label*>(&solved);
            if (label == nullptr) return refuse("the importer did not keep a text node");
            origin = place_text(*label, plan);
        }
        if (plan.in_grid && (std::abs(plan.width.value_or(box.width) - box.width) > kPlacementTolerance ||
                             std::abs(plan.height.value_or(box.height) - box.height) > kPlacementTolerance)) {
            report(kLayoutApproximatedCode, node.id, "properties.layout",
                   "the grid cell replaces the node's own size", Severity::warning, Disposition::lowered);
        }
        if (plan.ellipse && box.width > 0.0F && box.height > 0.0F && node.kind == SceneNode::Kind::rectangle) {
            auto outline = std::make_shared<PathGeometry>();
            outline->verbs = {PathVerb::move, PathVerb::arc, PathVerb::arc, PathVerb::close};
            outline->values = {0.0F, cy, cx, cy, 0.0F, 0.0F, 1.0F, box.width, cy,
                               cx, cy, 0.0F, 0.0F, 1.0F, 0.0F, cy};
            node.kind = SceneNode::Kind::path;
            node.path = outline;
        }
        if (plan.clips) {
            node.clip = NodeClip{.rect = {origin.x, origin.y, box.width, box.height},
                                 .radii = resolved_corner_radii(node),
                                 .clips_own_paint = node.kind == SceneNode::Kind::text,
                                 .path = node.path};
        }
        if (plan.rotation != 0.0F) {
            // CSS turns about the box's centre, a scene about its origin.
            const float angle = plan.rotation * std::numbers::pi_v<float> / 180.0F;
            const Affine2D turn{std::cos(angle), std::sin(angle), -std::sin(angle), std::cos(angle)};
            const float px = origin.x + cx;
            const float py = origin.y + cy;
            node.transform = concat(translation(px, py), concat(turn, translation(-px, -py)));
        }
        if (solved.child_count() != plan.children.size()) return refuse("the importer did not keep every node");
        node.children.reserve(plan.children.size());
        for (std::size_t i = 0; i < plan.children.size(); ++i) {
            copy_boxes(*solved.child_at(i), plan.children[i]);
            node.children.push_back(std::move(plan.children[i].node));
        }
    }

    std::vector<LoweringDiagnostic> diagnostics_;
    std::set<std::string> ids_;
    std::string id_;
    std::size_t count_ = 0;
    bool refused_ = false;
};

}  // namespace

DesignIrLowering lower_design_ir_json(std::string_view json, std::optional<DesignIrSize> size) {
    try {
        return Lowering{}.run(json, size);
    } catch (const std::exception& error) {
        return {std::nullopt, {{Severity::error, Disposition::unsupported, std::string(kInvalidDesignIrCode),
                                "", "", std::string("the document cannot be lowered: ") + error.what()}}};
    }
}

}  // namespace vellum::graphics
