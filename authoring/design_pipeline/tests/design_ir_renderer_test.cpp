// Lowers the documents packages/vellum-design-ir/test/renderer-cases.test.js
// normalizes, and checks the scene, its paint commands and the diagnostics.
#include <design_ir_renderer.hpp>

#include <vellum/graphics/paint_command.hpp>

#include <choc/text/choc_JSON.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <iterator>
#include <string>

namespace {

using namespace vellum::graphics;
using choc::value::ValueView;

int failures = 0;

void check(bool ok, const std::string& what) {
    if (ok) return;
    std::fprintf(stderr, "FAILED: %s\n", what.c_str());
    ++failures;
}
bool near(float a, float b) { return std::abs(a - b) < 0.01F; }

bool reports(const DesignIrLowering& result, std::string_view code, std::string_view property) {
    return std::any_of(result.diagnostics.begin(), result.diagnostics.end(), [&](const auto& found) {
        return found.code == code && found.property.ends_with(property);
    });
}

/// `value` as JSON with one change, to the object or scalar numbered `target`
/// depth first: an object gains an unknown member, a scalar becomes an array.
/// `path` receives where, and is left alone when there is no such value.
std::string mutate(const ValueView& value, int& target, const std::string& here, std::string& path) {
    if (value.isArray()) {
        std::string out = "[";
        for (std::uint32_t i = 0; i < value.size(); ++i) {
            out += (i ? "," : "") + mutate(value[i], target, here, path);
        }
        return out + "]";
    }
    const bool hit = !value.isVoid() && target-- == 0;
    if (hit) path = here + "/";
    if (!value.isObject()) return hit ? "[]" : choc::json::toString(value);
    std::string out = hit ? "{\"probe\":1" : "{";
    for (std::uint32_t i = 0; i < value.size(); ++i) {
        const auto member = value.getObjectMemberAt(i);
        out += (out.size() > 1 ? "," : "") + choc::json::getEscapedQuotedString(member.name) + ":" +
               mutate(member.value, target, here + "/" + std::string(member.name), path);
    }
    return out + "}";
}

/// Whether a value carries no paint: provenance, or identity of the node.
bool carries_no_paint(const std::string& path) {
    for (const auto prefix : {"/compiler/", "/source/", "/lossReport/", "/diagnostics/", "/tokens/"}) {
        if (path.starts_with(prefix)) return true;
    }
    for (const auto part : {"/identity/", "/name/", "/role/", "/figma/z_order/"}) {
        if (path.find(part) != std::string::npos) return true;
    }
    return false;
}

/// Every field of a document that lowers without a finding is either read or
/// reported: change any one of them and the result says so.
void check_nothing_is_silent(const std::string& name, const ValueView& document) {
    int probes = 0;
    for (int index = 0;; ++index) {
        std::string path;
        int target = index;
        const auto changed = mutate(document, target, "", path);
        if (path.empty()) break;
        if (carries_no_paint(path)) continue;
        ++probes;
        check(!lower_design_ir_json(changed).diagnostics.empty(), name + " drops a change at " + path);
    }
    check(probes > 40, name + " was probed");
}

void check_boxes(const std::string& name, const SceneNode& node, std::initializer_list<Rect> expected) {
    check(node.children.size() == expected.size(), name + " keeps its children");
    for (std::size_t i = 0; i < std::min(node.children.size(), expected.size()); ++i) {
        const auto& box = expected.begin()[i];
        const auto& got = node.children[i].bounds;
        check(near(got.x, box.x) && near(got.y, box.y) && near(got.width, box.width) && near(got.height, box.height),
              name + " child " + std::to_string(i) + " is at " + std::to_string(got.x) + "," +
                        std::to_string(got.y) + " " + std::to_string(got.width) + "x" + std::to_string(got.height));
    }
}

void check_shapes(const Scene& scene) {
    const auto& root = scene.root;
    check(root.fill.green8() == 255 && scene.background.alpha == 0.0F, "the root paints its own background");
    if (root.children.size() != 3) return check(false, "every shape is lowered");
    const auto& bar = root.children[0];
    const auto corner = bar.transform ? apply(*bar.transform, {0.0F, 0.0F}) : Point{};
    check(near(corner.x, 60.0F) && near(corner.y, -40.0F), "a rotation turns about the box centre");
    const auto& ellipse = root.children[1];
    check(ellipse.kind == SceneNode::Kind::path && ellipse.path && ellipse.path->values.size() == 16U &&
              ellipse.path->values[2] == 60.0F && ellipse.path->values[3] == 30.0F &&
              ellipse.fill.red8() == 255, "an ellipse has two radii and its fill");
    const auto& card = root.children[2];
    check(card.clip && !card.clip->clips_own_paint && card.clip->rect.width == 50.0F &&
              card.clip->radii.top_left == 8.0F && card.clip->radii.bottom_right == 8.0F,
          "hidden overflow clips the children to the rounded box");
    const auto commands = make_paint_commands(scene);
    const auto count = [&](PaintCommand::Kind kind) {
        return std::count_if(commands.begin(), commands.end(), [&](const auto& c) { return c.kind == kind; });
    };
    check(count(PaintCommand::Kind::path) == 1 && count(PaintCommand::Kind::begin_clip) == 1 &&
              count(PaintCommand::Kind::rectangle) == 4,
          "the scene lowers to paint commands");
}

void check_text(const SceneNode& root) {
    const auto& first = root.children[0];
    check(first.kind == SceneNode::Kind::text && first.text == "Line one\n\"H\xC3\xA9llo\" \xF0\x9F\x98\x80",
          "text keeps its newline, quotes and code points");
    check(first.font_size == 20.0F && first.font_weight == 700 && first.letter_spacing == 1.0F &&
              first.fill.blue8() == 255 && first.fill.red8() == 0, "text keeps its style");
    check(first.bounds.width > 40.0F && first.bounds.height > 40.0F, "both lines are measured");
    check(near(root.children[1].bounds.y, first.bounds.height + 4.0F), "measured text takes room in its column");
}

DesignIrLowering lower_with(std::string text, std::string_view from, std::string_view to) {
    const auto at = text.find(from);
    check(at != std::string::npos, "the fixture holds " + std::string(from));
    if (at != std::string::npos) text.replace(at, from.size(), to);
    return lower_design_ir_json(text);
}

void check_refusals(const ValueView& document) {
    const auto text = choc::json::toString(document);
    const auto swapped = [&](std::string_view from, std::string_view to) { return lower_with(text, from, to); };
    const auto refused = [](const DesignIrLowering& result, std::string_view code) {
        return !result.scene && reports(result, code, "");
    };
    check(refused(swapped("#ffffff", "{color.surface}"), kInvalidTokenReferenceCode), "a token is refused");
    check(refused(swapped("\"kind\": \"view\"", "\"kind\": \"hologram\""), kUnknownNodeTypeCode), "an unknown kind");
    check(reports(swapped("#ffffff", "whitish"), kStyleDroppedCode, "backgroundColor"), "an unknown colour");
    check(reports(swapped("\"overflow\": \"hidden\"", "\"overflow\": \"scroll\""), kStyleDroppedCode, "overflow"),
          "scrolling is reported");
    // Everything but the change is a document that lowers.
    const auto named = [&](const std::string& name) { return swapped("\"name\": \"frame\"", "\"name\": " + name); };
    for (const std::string bad : {"\"\\q\"", "\"\\ud83d\"", "\"\\u12\"", "\"\xFF\"", "\"\n\"", "\"a\", \"kind\": \"text\""}) {
        check(refused(named(bad), kInvalidDesignIrCode), "a name spelled " + bad + " is refused");
    }
    check(refused(lower_design_ir_json(text + " x"), kInvalidDesignIrCode), "text after the document is refused");
    const auto child = choc::json::toString(document["root"]["children"][0]["id"]);
    check(refused(swapped(child, choc::json::toString(document["root"]["id"])), kInvalidDesignIrCode), "a repeated id");
    check(refused(lower_design_ir_json(std::string(100000, '[')), kInvalidDesignIrCode), "refuses deep nesting");
    check(refused(swapped("\"schemaVersion\": ", "\"schemaVersion\": 9"), kInvalidDesignIrCode), "a newer schema");
}

}  // namespace

int main(int argc, char** argv) {
    std::ifstream file(argc > 1 ? argv[1] : "");
    const std::string source(std::istreambuf_iterator<char>(file), {});
    const auto cases = choc::json::parse(source);
    const auto lower = [&](const char* name) { return lower_design_ir_json(choc::json::toString(cases[name])); };
    const auto boxes = [&](const char* name, std::initializer_list<Rect> expected) {
        const auto result = lower(name);
        check(result.scene.has_value(), std::string(name) + " is lowered");
        if (result.scene) check_boxes(name, result.scene->root, expected);
        return result;
    };
    boxes("wrap", {{10, 5, 95, 40}, {115, 5, 95, 40}, {10, 245, 95, 40}});
    boxes("grow", {{0, 30, 40, 40}, {60, 40, 180, 20}, {260, 70, 40, 30}});
    boxes("sizing", {{0, 0, 60, 25}, {0, 25, 200, 145}, {0, 170, 60, 30}});
    boxes("limits", {{0, 0, 50, 15}, {0, 15, 35, 10}});
    boxes("shrink", {{0, 0, 80, 20}, {80, 0, 20, 20}});
    boxes("edges", {{143, 67, 40, 20}, {108, 14, 30, 20}, {176, 84, 20, 10}});
    // The fourth grid child is display: none.
    const auto grid = boxes("grid", {{0, 0, 100, 100}, {110, 110, 210, 100}, {220, 0, 100, 100}});
    check(grid.diagnostics.size() == 1 && reports(grid, kLayoutApproximatedCode, "properties.layout"),
          "a cell that replaces a node's size is reported once");
    const std::initializer_list<Rect> placed = {{0, 0, 100, 50}, {20, 200, 80, 40}, {0, 60, 100, 60},
                                                {140, 10, 120, 30}, {30, 40, 90, 30}, {300, 270, 80, 20}};
    boxes("absolute", placed);
    // An offset alone takes a child out of flow; not every producer names the position.
    auto unnamed = choc::json::toString(cases["absolute"]);
    for (std::size_t at; (at = unnamed.find("\"absolute\"")) != std::string::npos;) unnamed.replace(at, 10, "null");
    const auto offsets = lower_design_ir_json(unnamed);
    if (offsets.scene) check_boxes("offsets", offsets.scene->root, placed);
    check(offsets.scene.has_value(), "offsets are lowered");
    boxes("constraints", {{100, 0, 100, 40}, {200, 40, 100, 40}, {0, 80, 100, 120}});
    for (const auto name : {"wrap", "grow", "sizing", "limits", "shrink", "edges", "absolute", "constraints", "shapes", "text"}) {
        const auto result = lower(name);
        check(result.scene && result.diagnostics.empty(), std::string(name) + " is lowered without a finding");
        check_nothing_is_silent(name, cases[name]);
    }
    if (const auto shapes = lower("shapes"); shapes.scene) check_shapes(*shapes.scene);
    if (const auto text = lower("text"); text.scene) check_text(text.scene->root);
    const auto escaped = lower_with(choc::json::toString(cases["text"]), "\"Below\"", R"("{n}\t\u00e9\ud83d\ude00")");
    check(escaped.scene && escaped.scene->root.children[1].text == "{n}\t\xC3\xA9\xF0\x9F\x98\x80",
          "text keeps its braces and its escapes are decoded");
    const auto control = lower_with(choc::json::toString(cases["text"]), "Sentinel\": null", "Sentinel\": \"knob\"");
    check(reports(control, kNodeContentDroppedCode, "audioWidgetSentinel"), "a control is reported");

    const auto unlowered = lower("unlowered");
    for (const auto property : {"justify", "gridTemplateColumns", "overflow", "fontStyle", "verticalAlign",
                                "line_height", "text_decoration", "runs", "transform", "backgroundLinearGradient",
                                "boxShadow", "clipPath", "filter", "compositing", "border", "borderTopLeftRadius",
                                "textAlign", "z_index", "assetRef", "visible", "blend_mode", "properties.path"}) {
        check(reports(unlowered, kStyleDroppedCode, property) || reports(unlowered, kLayoutApproximatedCode, property),
              std::string("reports ") + property);
    }
    check(std::count_if(unlowered.diagnostics.begin(), unlowered.diagnostics.end(), [](const auto& found) {
              return found.code == kNodeContentDroppedCode;
          }) == 3, "reports the image, the path and the button text it does not draw");
    check_refusals(cases["shapes"]);
    if (failures == 0) std::puts("design-ir-renderer: ok");
    return failures == 0 ? 0 : 1;
}
