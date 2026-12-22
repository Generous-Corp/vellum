#include "design_ir_renderer.hpp"

#include <vellum/graphics/limits.hpp>
#include <vellum/graphics/scene_acceptance.hpp>

#include <vellum/view/css_effect_parse.hpp>
#include <vellum/view/css_gradient.hpp>
#include <vellum/view/design_import.hpp>
#include <vellum/view/design_ir_io.hpp>
#include <vellum/view/view.hpp>

#include "strict_json.hpp"

#include <algorithm>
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
    bool ellipse = false;
    bool clips = false;
    bool in_grid = false;
};

class Lowering final {
public:
    DesignIrLowering run(std::string_view json) {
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
        top.ignore({"compiler", "source", "diagnostics", "lossReport", "tokens"});
        if (const auto assets = top.take("assets"); assets && assets->size() > 0) {
            report(kNodeContentDroppedCode, "", "assets", "the document's assets are not loaded");
        }
        const auto root = top.take("root");
        report_rest("", top);
        if (!root || !root->isObject()) return refuse_document("root is not a node");
        auto plan = lower_node(*root, 0, nullptr);
        if (refused_) return {std::nullopt, std::move(diagnostics_)};
        if (!plan) return refuse_document("the root node is display: none");
        place(*plan);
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
        if (is_text) lower_text(type, content.value_or(""), plan.node, plan.box, style);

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
        for (Fields* seen : {&layout, &paint, &type, &aside_layout, &aside_style, &source,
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
            // The importer would stretch to the whole parent. The captured
            // rectangle already meets the constraint at the design's own size.
            if (absolute && sized && text(constraints, axis) == "STRETCH") continue;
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

    /// Text defaults are written into the box as well, so the importer measures
    /// the type the scene draws.
    void lower_text(Fields& type, const std::string& content, SceneNode& node, Value& box, Value& style) {
        node.kind = SceneNode::Kind::text;
        node.text = content;
        node.fill = color(type, "color").value_or(TextStyle{}.color);
        node.font_family = text(type, "fontFamily").value_or(node.font_family);
        node.font_size = number(type, "fontSize").value_or(node.font_size);
        node.font_weight = static_cast<int>(number(type, "fontWeight", 1.0, 1000.0)
                                                .value_or(static_cast<float>(node.font_weight)));
        node.letter_spacing = number(type, "letterSpacing", -kMaxFloat32).value_or(0.0F);
        box.addMember("type", std::string("text"));
        box.addMember("content", content);
        // The scene breaks a line only where the text does.
        if (content.find('\n') != std::string::npos) style.addMember("white_space", std::string("pre"));
        style.addMember("font_family", node.font_family);
        style.addMember("font_size", static_cast<double>(node.font_size));
        style.addMember("font_weight", static_cast<std::int64_t>(node.font_weight));
        style.addMember("letter_spacing", static_cast<double>(node.letter_spacing));
    }

    /// Solves the boxes with the design importer and copies them back.
    void place(Plan& root) {
        if (!root.width || !root.height) {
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
        tree->set_bounds({0.0F, 0.0F, root.width.value_or(800.0F), root.height.value_or(600.0F)});
        tree->layout_children();
        copy_boxes(*tree, root);
    }

    void copy_boxes(const view::View& solved, Plan& plan) {
        auto& node = plan.node;
        const auto box = solved.bounds();
        const float cx = box.width * 0.5F;
        const float cy = box.height * 0.5F;
        node.bounds = {box.x, box.y, box.width, box.height};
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
            node.clip = NodeClip{.rect = {0.0F, 0.0F, box.width, box.height},
                                 .radii = resolved_corner_radii(node),
                                 .clips_own_paint = node.kind == SceneNode::Kind::text,
                                 .path = node.path};
        }
        if (plan.rotation != 0.0F) {
            // CSS turns about the box's centre, a scene about its origin.
            const float angle = plan.rotation * std::numbers::pi_v<float> / 180.0F;
            const Affine2D turn{std::cos(angle), std::sin(angle), -std::sin(angle), std::cos(angle)};
            node.transform = concat(translation(cx, cy), concat(turn, translation(-cx, -cy)));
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

DesignIrLowering lower_design_ir_json(std::string_view json) {
    try {
        return Lowering{}.run(json);
    } catch (const std::exception& error) {
        return {std::nullopt, {{Severity::error, Disposition::unsupported, std::string(kInvalidDesignIrCode),
                                "", "", std::string("the document cannot be lowered: ") + error.what()}}};
    }
}

}  // namespace vellum::graphics
