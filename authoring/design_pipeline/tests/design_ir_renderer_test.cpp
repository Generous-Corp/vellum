// Lowers the documents packages/vellum-design-ir/test/renderer-cases.test.js
// normalizes, and checks the scene, its paint commands and the diagnostics.
#include <design_ir_renderer.hpp>

#include <vellum/graphics/paint_command.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/graphics/skia_raster_surface.hpp>

#include <choc/text/choc_JSON.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <iterator>
#include <limits>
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

std::string findings(const DesignIrLowering& result) {
    std::string out;
    for (const auto& found : result.diagnostics) out += found.node_id + " " + found.property + ": " + found.message + "\n";
    return out;
}

/// Every field of a document is either read or reported: change any one of
/// them and the findings change.
void check_nothing_is_silent(const std::string& name, const ValueView& document) {
    const auto before = findings(lower_design_ir_json(choc::json::toString(document)));
    int probes = 0;
    for (int index = 0;; ++index) {
        std::string path;
        int target = index;
        const auto changed = mutate(document, target, "", path);
        if (path.empty()) break;
        if (carries_no_paint(path)) continue;
        ++probes;
        check(findings(lower_design_ir_json(changed)) != before, name + " drops a change at " + path);
    }
    check(probes > 40, name + " was probed");
}

DesignIrLowering lower_with(std::string text, std::string_view from, std::string_view to) {
    // The diagnostics before the tree repeat its values.
    const auto at = text.find(from, text.find("\"root\": "));
    check(at != std::string::npos, "the fixture holds " + std::string(from));
    if (at != std::string::npos) text.replace(at, from.size(), to);
    return lower_design_ir_json(text);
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

/// The lines and widths the scene's own shaper gives a text node.
TextLayoutMetrics drawn(const SceneNode& node) {
    auto runs = node.text_runs;
    if (runs.empty()) {
        runs = {{node.text, {node.font_family, node.font_weight, node.font_size, node.letter_spacing}}};
    }
    TextLayoutMetrics metrics;
    std::string error;
    check(SkiaDawnSurface::measure_text(runs, {.layout = node.text_layout, .width = node.bounds.width}, metrics, {},
                                        &error), node.id + " is measured: " + error);
    return metrics;
}
float middle(const SceneNode& node) { return node.bounds.y + node.bounds.height * 0.5F; }
float bottom(const SceneNode& node) { return node.bounds.y + node.bounds.height; }

/// The pixels a lowered text node paints, black on white, from its box's corner.
SkiaRasterFrame painted(SceneNode node) {
    node.fill = Color::hex(0x000000);
    for (auto& run : node.text_runs) run.style.color = node.fill;
    node.bounds.x = 0.0F;
    node.bounds.y = 0.0F;
    Scene scene;
    scene.width = 200.0F;
    scene.height = 100.0F;
    scene.background = Color::hex(0xFFFFFF);
    scene.root.bounds = {0.0F, 0.0F, 200.0F, 100.0F};
    scene.root.children = {std::move(node)};
    std::string error;
    auto frame = render_skia_raster_rgba(scene, {}, &error);
    check(frame.pixels.size() == 200U * 100U * 4U, "the text is painted: " + error);
    return frame;
}
/// Whether any pixel of the rows from `top` up to `bottom` has ink.
bool has_ink(const SkiaRasterFrame& frame, std::size_t top, std::size_t bottom) {
    const auto row = std::size_t{frame.width} * 4U;
    for (auto i = top * row; i < std::min(bottom * row, frame.pixels.size()); i += 4U) {
        if (frame.pixels[i] < 128U) return true;
    }
    return false;
}
/// Whether a node paints what the same node does with every run in `family`.
bool paints_in(const SceneNode& node, const std::string& family) {
    auto named = node;
    named.font_family = family;
    for (auto& run : named.text_runs) run.style.font_family = family;
    return painted(node).pixels == painted(named).pixels;
}

/// Pulp's text-runs.test.ts, from the nodes its exporter writes.
void check_runs(const DesignIrLowering& result) {
    const auto& nodes = result.scene->root.children;
    const auto& mixed = nodes[0];
    if (mixed.text_runs.size() != 2) return check(false, "a run splits its text");
    const auto& first = mixed.text_runs[0];
    const auto& second = mixed.text_runs[1];
    check(first.text == "H\xC3\xA9llo " && second.text == "world", "run offsets count UTF-8 bytes");
    check(first.style.font_weight == 700 && !first.style.underline && second.style.font_weight == 400 &&
              second.style.underline && second.style.font_size == 12.0F && second.style.color.red8() == 255 &&
              second.inherits_color, "a run changes only what it names");
    check(near(middle(mixed), 30.0F) && near(mixed.bounds.x, 10.0F), "middle centres the line in its box");
    check(nodes[1].text_runs[1].style.font_family == "Inter" && reports(result, kStyleDroppedCode, "runs[0].fontFamily"),
          "a run in a family that is not packaged is drawn in Inter and reported");
    check(paints_in(nodes[1], "Inter") && !paints_in(nodes[1], "Noto Sans Arabic"), "the run is painted in Inter");
    check(nodes[2].text_runs.empty() && near(nodes[2].bounds.y, 0.0F), "plain text has no runs and starts at the top");
    check(nodes[3].text_runs[0].style.letter_spacing == 4.0F && nodes[3].text_runs[1].style.letter_spacing == 0.0F,
          "a run resets letter spacing");
    const auto slants = [&](const SceneNode& node) {
        return std::count_if(result.diagnostics.begin(), result.diagnostics.end(), [&](const auto& found) {
            return found.node_id == node.id && found.property.ends_with("fontStyle");
        });
    };
    check(slants(nodes[4]) == 2 && slants(nodes[5]) == 1, "every slant is reported and a reset is not");
    const auto& empty = nodes[6];
    check(empty.kind == SceneNode::Kind::text && empty.text.empty() && empty.font_size == 14.0F &&
              empty.font_weight == 700 && empty.letter_spacing == 2.0F && empty.fill.red8() == 255,
          "empty text keeps its style");
    check(empty.text_layout && empty.text_layout->align == TextAlign::center && empty.text_layout->ellipsis &&
              empty.text_layout->max_lines == 2U && near(empty.text_layout->line_height, 18.0F / 14.0F),
          "empty text keeps its layout");
    auto whole = nodes[7];
    whole.text_layout.reset();
    check(nodes[7].text_layout->ellipsis && drawn(nodes[7]).lines == 1 && drawn(nodes[7]).metrics.width <= 80.0F &&
              drawn(whole).metrics.width > 80.0F, "text too wide for one line ends in an ellipsis");
    check(reports(result, kStyleDroppedCode, "text.fontWeight"), "a weight without a packaged face is reported");
    check(std::all_of(result.diagnostics.begin(), result.diagnostics.end(), [](const auto& found) {
              return found.property.ends_with("fontFamily") || found.property.ends_with("fontStyle") ||
                     (found.property.ends_with("fontWeight") && found.severity == LoweringDiagnostic::Severity::info);
          }), "only families, slants and weights without a face are reported");
}

void check_paragraphs(const SceneNode& root) {
    const auto& nodes = root.children;
    for (const auto& node : nodes) {
        const auto lines = static_cast<float>(drawn(node).lines);
        check(node.text_layout && near(node.bounds.height, lines * node.text_layout->line_height * node.font_size),
              node.id + " is drawn on the lines the importer placed");
    }
    const auto& centred = nodes[0];
    check(centred.text_layout->align == TextAlign::center && drawn(centred).lines > 1 && centred.bounds.width == 120.0F &&
              near(centred.bounds.height, 20.0F * static_cast<float>(drawn(centred).lines)) &&
              near(middle(centred), 60.0F), "wrapped text keeps its width, line height and centre");
    const auto& hugged = nodes[1];
    check(hugged.text_layout->align == TextAlign::end && drawn(hugged).lines == 1 &&
              hugged.bounds.width > drawn(hugged).metrics.width + 10.0F &&
              near(hugged.bounds.x + hugged.bounds.width, 200.0F + std::ceil(drawn(hugged).metrics.width)),
          "text in a box of its own width stays on one line and keeps its right edge");
    const auto& cut = nodes[2];
    check(cut.text_layout->align == TextAlign::justify && cut.text_layout->ellipsis && drawn(cut).lines == 2 &&
              near(bottom(cut), 200.0F) && near(cut.bounds.height, 40.0F), "a line limit cuts the text at the bottom");
    const auto& title = nodes[3];
    check(title.text == "One \xC3\xA9lan Three-four 5Th" && drawn(title).lines == 1 && near(middle(title), 210.0F) &&
              near(title.bounds.x + title.bounds.width * 0.5F, 100.0F),
          "nowrap text is one line, capitalized and centred in a box taller than its font");
    const auto& upper = nodes[4];
    check(upper.text == "UPPER \xC3\xA9" && upper.underline && upper.strikethrough, "text is transformed and decorated");
    check(upper.clip && near(upper.bounds.x + upper.clip->rect.x, 150.0F) &&
              near(upper.bounds.y + upper.clip->rect.y, 100.0F) && upper.clip->rect.height == 60.0F,
          "moving the text leaves its clip on the box");
    const Point centre{200.0F - upper.bounds.x, 130.0F - upper.bounds.y};
    const auto turned = upper.transform ? apply(*upper.transform, centre) : Point{};
    check(near(turned.x, centre.x) && near(turned.y, centre.y) && !near(upper.bounds.y, 100.0F),
          "moved text still turns about the box centre");
    check(drawn(nodes[6]).lines == 2 && drawn(nodes[6]).metrics.width > 80.0F,
          "a line the scene sets wider than its hugged box is not broken again");
    // Inter's ascent and descent are 0.969 and 0.241 of its size.
    check(std::abs(drawn(nodes[7]).metrics.baseline - (40.0F + 14.0F * (0.969F - 0.241F)) * 0.5F) < 0.5F &&
              near(nodes[7].bounds.y, 200.0F), "a tall line has its spare height above and below the text");
    const auto& runs = nodes[5].text_runs;
    if (runs.size() != 5) return check(false, "each character has its run");
    check(runs[0].text == "a" && runs[1].text == "\xC3\xA9" && runs[2].text == "\xE2\x82\xAC" &&
              runs[3].text == "\xF0\x9F\x98\x80" && runs[4].text == "b", "runs are sorted and split between characters");
    check(runs[0].style.letter_spacing == 1.0F && runs[1].style.letter_spacing == 0.0F && runs[1].style.strikethrough &&
              !runs[2].style.strikethrough && runs[2].style.color.green8() == 255, "each run has its own style");
    check(runs[0].inherits_color && !runs[2].inherits_color && !runs[3].inherits_color, "a colour a run names is its own");
}

void check_run_ranges(const std::string& paragraphs) {
    const auto starts = lower_with(paragraphs, R"("end": 10, "start": 6)", R"("end": 11, "start": 7)");
    const auto& moved = starts.scene->root.children[5].text_runs;
    check(reports(starts, kStyleDroppedCode, "runs[2]") && moved[3].text == "\xF0\x9F\x98\x80" && moved[3].inherits_color &&
              moved[4].text == "b" && !moved[4].inherits_color, "a run that starts inside a character starts after it");
    const std::string end = R"("end": 3, "letterSpacing": )";
    const auto overlap = lower_with(paragraphs, end, R"("end": 6, "letterSpacing": )");
    check(reports(overlap, kStyleDroppedCode, "runs[0]") &&
              overlap.scene->root.children[5].text_runs[1].text == "\xC3\xA9\xE2\x82\xAC", "the earlier run wins an overlap");
    const auto ends = lower_with(paragraphs, end, R"("end": 2, "letterSpacing": )");
    check(reports(ends, kStyleDroppedCode, "runs[1]") && ends.scene->root.children[5].text_runs[1].text == "\xC3\xA9",
          "a run that ends inside a character ends after it");
}

void check_unpackaged_family(const std::string& fonts) {
    // The first node is "Hello" in Inter.
    for (const std::string asked : {"IBM Plex Mono", "inter"}) {
        const auto result = lower_with(fonts, R"("fontFamily": "Inter")", R"("fontFamily": ")" + asked + "\"");
        const auto& node = result.scene->root.children[0];
        check(paints_in(node, "Inter") && !paints_in(node, "Noto Sans Arabic"), asked + " is painted in Inter");
        check(reports(result, kStyleDroppedCode, "fontFamily") == (asked != "inter"), asked + " is reported when replaced");
    }
}

/// Draws a node as Pulp's font goldens do: black on white in 128 by 32 pixels,
/// from x 4 on a baseline at 22.
SkiaRasterFrame golden_frame(SceneNode node) {
    node.fill = Color::hex(0x000000);
    node.bounds.x = 4.0F;
    node.bounds.y = 22.0F - drawn(node).metrics.baseline;
    Scene scene;
    scene.width = 128.0F;
    scene.height = 32.0F;
    scene.background = Color::hex(0xFFFFFF);
    scene.root.bounds = {0.0F, 0.0F, 128.0F, 32.0F};
    scene.root.children = {std::move(node)};
    std::string error;
    auto frame = render_skia_raster_rgba(scene, {}, &error);
    check(frame.width == 128U && frame.height == 32U, "the golden is drawn: " + error);
    return frame;
}
/// Pulp's digest for this platform: the pixels with ink and their summed darkness, to 5%.
void check_golden(const SceneNode& node, double ink, double darkness) {
    const auto frame = golden_frame(node);
    double found_ink = 0.0;
    double found_darkness = 0.0;
    for (std::size_t i = 0; i < frame.pixels.size(); i += 4U) {
        found_ink += frame.pixels[i] < 255U ? 1.0 : 0.0;
        found_darkness += 255.0 - frame.pixels[i];
    }
    check(std::abs(found_ink - ink) <= ink * 0.05 && std::abs(found_darkness - darkness) <= darkness * 0.05,
          node.text + " has " + std::to_string(found_ink) + " pixels of ink, darkness " + std::to_string(found_darkness));
    check(golden_frame(node).pixels == frame.pixels, node.text + " is drawn alike twice");
}

/// The strings of Pulp's font goldens. The Japanese digest is not met: Pulp
/// takes a system face, and the packaged one is drawn at its thin default.
void check_fonts(const DesignIrLowering& result) {
    const auto& nodes = result.scene->root.children;
#if defined(__linux__)
    // FreeType draws lighter edges than CoreText; Pulp keeps its own values too.
    check_golden(nodes[0], 197.0, 23436.0);
    check_golden(nodes[2], 332.0, 34617.0);
#elif defined(_WIN32)
    // DirectWrite too. The glyphs are the same: cli/tests/test_design_tool.py
    // compares the box they fill when enlarged.
    check_golden(nodes[0], 194.0, 24748.0);
    check_golden(nodes[2], 286.0, 38121.0);
#else
    check_golden(nodes[0], 210.0, 30518.0);
    check_golden(nodes[2], 355.0, 47560.0);
#endif
    const auto cjk = drawn(nodes[1]).metrics;
    // Noto Sans JP sets each character one em wide under an ascent of 1.16.
    auto natural = nodes[1];
    natural.text_layout.reset();
    check(near(cjk.width, 42.0F) && near(drawn(natural).metrics.baseline, 16.24F), "Japanese falls back to Noto Sans JP");
    check(near(drawn(nodes[2]).metrics.width, 11.0F * 7.2F), "JetBrains Mono is monospaced");
    auto regular = nodes[3];
    regular.font_weight = 400;
    check(nodes[3].font_family == "Jost" && drawn(nodes[3]).metrics.width > drawn(regular).metrics.width + 1.0F,
          "a quoted family list finds the packaged bold face");
    check(!paints_in(nodes[3], "Inter") && !paints_in(nodes[3], "Noto Sans Arabic"), "the list is painted in Jost");
    check(std::count_if(result.diagnostics.begin(), result.diagnostics.end(), [](const auto& found) {
              return found.message.starts_with("no packaged Noto Sans JP face");
          }) == 1, "Japanese at a regular weight is reported");
    check(result.diagnostics.size() == 2 && reports(result, kNodeContentDroppedCode, "fontFamilyAssets"),
          "the document's own fonts are reported");
}

void check_text(const SceneNode& root) {
    const auto& first = root.children[0];
    // Two lines of 28 pixels.
    const auto frame = painted(first);
    check(has_ink(frame, 0U, 26U) && has_ink(frame, 30U, 56U) && !has_ink(frame, 58U, 100U), "both lines are painted");
    check(first.kind == SceneNode::Kind::text && first.text == "Line one\n\"H\xC3\xA9llo\" \xF0\x9F\x98\x80",
          "text keeps its newline, quotes and code points");
    check(first.font_size == 20.0F && first.font_weight == 700 && first.letter_spacing == 1.0F &&
              first.fill.blue8() == 255 && first.fill.red8() == 0, "text keeps its style");
    check(drawn(first).lines == 2 && first.bounds.height > 40.0F, "both lines are drawn");
    check(root.children[1].bounds.y > bottom(first) + 3.9F, "measured text takes room in its column");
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
    for (const float bad : {0.0F, -1.0F, std::numeric_limits<float>::infinity(), std::nanf("")}) {
        check(refused(lower_design_ir_json(text, DesignIrSize{bad, 10.0F}), kInvalidDesignIrCode) &&
                  refused(lower_design_ir_json(text, DesignIrSize{10.0F, bad}), kInvalidDesignIrCode),
              "a size of " + std::to_string(bad) + " is refused");
    }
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
    for (const auto name : {"wrap", "grow", "sizing", "limits", "shrink", "edges", "absolute", "constraints", "shapes",
                            "text", "paragraphs", "runs", "fonts"}) {
        const auto result = lower(name);
        const bool finds = std::string_view(name) == "runs" || std::string_view(name) == "fonts";
        check(result.scene && (finds || result.diagnostics.empty()),
              std::string(name) + " is lowered without a finding");
        check_nothing_is_silent(name, cases[name]);
    }
    if (const auto shapes = lower("shapes"); shapes.scene) check_shapes(*shapes.scene);
    if (const auto text = lower("text"); text.scene) check_text(text.scene->root);
    if (const auto runs = lower("runs"); runs.scene) check_runs(runs);
    if (const auto fonts = lower("fonts"); fonts.scene) check_fonts(fonts);
    if (const auto paragraphs = lower("paragraphs"); paragraphs.scene) check_paragraphs(paragraphs.scene->root);
    check_unpackaged_family(choc::json::toString(cases["fonts"]));
    check_run_ranges(choc::json::toString(cases["paragraphs"]));
    const auto escaped = lower_with(choc::json::toString(cases["text"]), "\"Below\"", R"("{n}\t\u00e9\ud83d\ude00")");
    check(escaped.scene && escaped.scene->root.children[1].text == "{n}\t\xC3\xA9\xF0\x9F\x98\x80",
          "text keeps its braces and its escapes are decoded");
    const auto control = lower_with(choc::json::toString(cases["text"]), "Sentinel\": null", "Sentinel\": \"knob\"");
    check(reports(control, kNodeContentDroppedCode, "audioWidgetSentinel"), "a control is reported");

    const auto unlowered = lower("unlowered");
    for (const auto property : {"justify", "gridTemplateColumns", "overflow", "fontStyle", "fontFamily",
                                "line_height", "text_decoration", "text_transform", "white_space", "text_overflow",
                                "runs[0]", "runs[1].color", "runs[1].italic", "runs[1].fontVariant",
                                "runs[1].textDecoration", "runs[2]",
                                "figma:text_auto_resize", "figma:text_truncation", "figma:hyperlink",
                                "ellipsis", "runs", "transform", "backgroundLinearGradient",
                                "boxShadow", "clipPath", "filter", "compositing", "border", "borderTopLeftRadius",
                                "z_index", "assetRef", "visible", "blend_mode", "properties.path"}) {
        check(reports(unlowered, kStyleDroppedCode, property) || reports(unlowered, kLayoutApproximatedCode, property),
              std::string("reports ") + property);
    }
    check(reports(unlowered, kStyleDroppedCode, "figma:max_lines") &&
              reports(unlowered, kLayoutApproximatedCode, "figma:max_lines"),
          "reports a line limit it cannot read and one its box ignores");
    check(std::count_if(unlowered.diagnostics.begin(), unlowered.diagnostics.end(), [](const auto& found) {
              return found.code == kNodeContentDroppedCode;
          }) == 3, "reports the image, the path and the button text it does not draw");
    check_refusals(cases["shapes"]);
    if (failures == 0) std::puts("design-ir-renderer: ok");
    return failures == 0 ? 0 : 1;
}
