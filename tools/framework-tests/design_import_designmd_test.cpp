// Checks the DESIGN.md importer's `css-vars` export and its color validation:
// the export's naming, prefix, ordering and value handling, and the color
// shapes the lint accepts or flags (angle units, `color-mix()` weights).

#include "framework_test.hpp"

#include <vellum/view/design_sources.hpp>

#include <string>
#include <fstream>
#include <filesystem>

using namespace vellum::view;

namespace {

bool contains(const std::string& text, const std::string& needle) {
    return text.find(needle) != std::string::npos;
}

DesignMdParseResult parse_colors(const std::string& color_lines) {
    return parse_designmd("---\nname: Test\ncolors:\n" + color_lines + "---\n");
}

bool has_color_shape_warning(const DesignMdParseResult& parsed) {
    for (const auto& diagnostic : parsed.diagnostics) {
        if (diagnostic.code == "color-shape") return true;
    }
    return false;
}

const char* kSystem = R"(---
name: Test
colors:
  primary: "#112233"
  background:
    light: "#ffffff"
rounded:
  sm: 4px
spacing:
  base: 8
typography:
  body:
    fontFamily: Inter
    fontSize: 16px
---
)";

} // namespace

FRAMEWORK_TEST(css_vars_emits_a_root_block_with_group_qualified_names) {
    const std::string css = export_css_vars(parse_designmd(kSystem));
    CHECK(css.rfind(":root {\n", 0) == 0);
    CHECK(contains(css, "  --color-primary: #112233;\n"));
    CHECK(contains(css, "  --color-background-light: #ffffff;\n"));
    CHECK(contains(css, "  --rounded-sm: 4px;\n"));
    CHECK(contains(css, "  --spacing-base: 8px;\n"));
    CHECK(contains(css, "  --typography-body-fontFamily: Inter;\n"));
    CHECK(css.size() >= 2 && css.compare(css.size() - 2, 2, "}\n") == 0);
}

FRAMEWORK_TEST(css_vars_prefix_is_applied_and_normalized) {
    const auto parsed = parse_designmd(kSystem);
    CHECK(contains(export_css_vars(parsed, "ds"), "  --ds-color-primary: #112233;\n"));
    CHECK(contains(export_css_vars(parsed, "--my ds--"), "  --my-ds-color-primary: #112233;\n"));
    CHECK(contains(export_css_vars(parsed, "---"), "  --color-primary: #112233;\n"));
    CHECK(!contains(export_css_vars(parsed, "ds"), "--color-primary"));
}

FRAMEWORK_TEST(css_vars_output_is_sorted_and_repeatable) {
    const auto parsed = parse_designmd(kSystem);
    const std::string first = export_css_vars(parsed);
    CHECK(first == export_css_vars(parse_designmd(kSystem)));
    const auto at = [&](const char* name) { return first.find(name); };
    CHECK(at("--color-background-light") < at("--color-primary"));
    CHECK(at("--color-primary") < at("--rounded-sm"));
    CHECK(at("--rounded-sm") < at("--spacing-base"));
    CHECK(at("--spacing-base") < at("--typography-body-fontFamily"));
}

FRAMEWORK_TEST(css_vars_sanitizes_names_and_drops_collisions) {
    const auto parsed = parse_designmd(
        "---\nname: Test\ncolors:\n  \"a b\": \"#000000\"\n  a.b: \"#111111\"\n---\n");
    const std::string css = export_css_vars(parsed);
    CHECK(contains(css, "  --color-a-b: #"));
    CHECK(css.find("--color-a-b:") == css.rfind("--color-a-b:"));
}

FRAMEWORK_TEST(css_vars_refuses_values_that_would_escape_their_declaration) {
    const auto parsed = parse_designmd(
        "---\nname: Test\ntypography:\n  body:\n    fontFamily: \"Inter;} body { x: y\"\n"
        "    fontSize: \"calc(1px\"\n    fontWeight: \"a /* b\"\n"
        "    lineHeight: \"he said \\\"hi\"\n"
        "  label:\n    fontFamily: \"Inter Display\"\n---\n");
    const std::string css = export_css_vars(parsed);
    CHECK(!contains(css, "body-fontFamily"));
    CHECK(!contains(css, "body-fontSize"));
    CHECK(!contains(css, "body-fontWeight"));
    CHECK(contains(css, "  --typography-label-fontFamily: Inter Display;\n"));
    // Every line is a whole declaration, and there is exactly one block.
    CHECK(css.find('{') == css.rfind('{'));
    CHECK(css.find('}') == css.rfind('}'));
}

FRAMEWORK_TEST(css_vars_exports_resolved_spacing_and_rounded_aliases) {
    const auto parsed = parse_designmd(
        "---\nname: Test\nrounded:\n  sm: 4px\n  pill: \"{rounded.sm}\"\n"
        "spacing:\n  base: 8\n  alias: \"{spacing.base}\"\n---\n");
    const std::string css = export_css_vars(parsed);
    CHECK(contains(css, "  --spacing-base: 8px;\n"));
    CHECK(contains(css, "  --spacing-alias: 8px;\n"));
    CHECK(contains(css, "  --rounded-sm: 4px;\n"));
    CHECK(contains(css, "  --rounded-pill: 4px;\n"));
}

FRAMEWORK_TEST(css_vars_of_an_empty_system_is_an_empty_block) {
    CHECK(export_css_vars(parse_designmd("---\nname: Empty\n---\n")) == ":root {\n}\n");
}

FRAMEWORK_TEST(color_mix_requires_explicit_percentage_weights) {
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red 30%, blue)\"\n")));
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in oklch, #ff0000, #0000ff 25%)\"\n")));
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, 40% red, blue 60%)\"\n")));
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, rgb(1 2 3) 50%, hsl(10 20% 30%))\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red 30, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red, blue 0.5)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, 30 red, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red 130%, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red 30%)\"\n")));
}

FRAMEWORK_TEST(color_mix_accepts_substitutions_and_checks_the_interpolation_method) {
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, var(--brand) 30%, blue)\"\n")));
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in oklch longer hue, red, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in nonsense, red, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb longer hue, red, blue)\"\n")));
    CHECK(has_color_shape_warning(parse_colors("  a: \"color-mix(srgb, red, blue)\"\n")));
}

FRAMEWORK_TEST(color_mix_weights_use_one_percentage_grammar_in_both_positions) {
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red 5e1%, blue)\"\n")));
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, 5e1% red, blue)\"\n")));
    CHECK(!has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red 100%, blue 0%)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red -10%, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, -10% red, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, red 100.5%, blue)\"\n")));
    CHECK(has_color_shape_warning(
        parse_colors("  a: \"color-mix(in srgb, 101% red, blue)\"\n")));
}

FRAMEWORK_TEST(angle_units_in_color_functions_are_valid_colors) {
    CHECK(!has_color_shape_warning(parse_colors("  a: \"hsl(100grad 50% 50%)\"\n")));
    CHECK(!has_color_shape_warning(parse_colors("  a: \"hwb(0.25turn 10% 10%)\"\n")));
    CHECK(!has_color_shape_warning(parse_colors("  a: \"oklch(60% 0.2 1.5rad)\"\n")));
    CHECK(!has_color_shape_warning(parse_colors("  a: \"lch(50% 40 120deg)\"\n")));
}

FRAMEWORK_TEST(tailwind_v4_escapes_line_breaks_in_font_family_names) {
    const auto parsed = parse_designmd(
        "---\nname: Test\ntypography:\n  body:\n    fontFamily: \"Inter\\nSans\"\n---\n");
    const std::string css = export_tailwind_v4_css(parsed);
    CHECK(contains(css, "  --font-body: Inter\\a Sans;\n"));
    CHECK(!contains(css, "Inter\nSans"));
}

FRAMEWORK_TEST(designmd_050_merges_interleaved_blocks_and_motion) {
    const auto parsed = parse_designmd(
        "## Shapes\nprose\n## Voice & Content Strategy\nUse sentence case.\n## Components\n"
        "```yaml\ncolors:\n  light:\n    surface: '#ffffff'\nmotion:\n  enter:\n    duration: 250ms\n    delay: 0ms\n    timingFunction: ease-out\n```\n"
        "```yaml\nspacing:\n  sm: 4px\n```\n");
    CHECK(parsed.ir.tokens.colors.count("light.surface") == 1);
    CHECK(parsed.ir.tokens.dimensions.count("spacing-sm") == 1);
    CHECK(parsed.ir.tokens.dimensions.count("motion.duration.enter") == 1);
    CHECK(parsed.ir.tokens.strings.at("motion.easing.enter") == "ease-out");
    CHECK(parsed.prose_sections.at("Voice & Content Strategy").find("sentence case") != std::string::npos);
}

FRAMEWORK_TEST(designmd_050_rejects_duplicate_block_keys) {
    const auto parsed = parse_designmd("```yaml\ncolors: {}\n```\n```yaml\ncolors: {}\n```\n");
    bool rejected = false;
    for (const auto& d : parsed.diagnostics) rejected |= d.code == "duplicate-top-level-key";
    CHECK(rejected);
}

FRAMEWORK_TEST(css_vars_rejects_unsafe_names) {
    const auto parsed = parse_designmd("---\nname: Test\ncolors:\n  'bad;name': '#000000'\n---\n");
    CHECK(export_css_vars(parsed).find("bad-name") == std::string::npos);
}

FRAMEWORK_TEST(designmd_050_external_reference_escape_is_rejected) {
    const auto dir = std::filesystem::temp_directory_path() / "vellum-designmd-050-test";
    std::filesystem::create_directories(dir);
    { std::ofstream(dir / "DESIGN.md") << "See `@../outside.html#x`\n"; }
    const auto parsed = parse_designmd_file(dir / "DESIGN.md");
    bool rejected = false;
    for (const auto& d : parsed.diagnostics) rejected |= d.code == "external-ref-escape";
    CHECK(rejected);
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(designmd_external_reference_to_the_parent_itself_is_rejected) {
    const auto dir = std::filesystem::temp_directory_path() / "vellum-designmd-ref-parent-test";
    std::filesystem::create_directories(dir);
    // The reference pattern needs an extension. In "@..#v1.0" it reads "..#v1" as
    // the name and ".0" as the extension, so it matches. The path is then cut at
    // the "#", which leaves exactly "..".
    { std::ofstream(dir / "DESIGN.md") << "See `@..#v1.0` and `@../sibling.md`\n"; }
    const auto parsed = parse_designmd_file(dir / "DESIGN.md");
    int parent = 0, sibling = 0;
    for (const auto& d : parsed.diagnostics) {
        if (d.code != "external-ref-escape") continue;
        parent += d.path == "..#v1.0";
        sibling += d.path == "../sibling.md";
    }
    CHECK(parent == 1);
    CHECK(sibling == 1);
    std::filesystem::remove_all(dir);
}

FRAMEWORK_TEST(designmd_external_reference_starting_with_two_dots_stays_allowed) {
    const auto dir = std::filesystem::temp_directory_path() / "vellum-designmd-ref-dots-test";
    std::filesystem::create_directories(dir);
    { std::ofstream(dir / "..notes.md") << "# v1\n"; }
    { std::ofstream(dir / "DESIGN.md") << "See `@..notes.md`\n"; }
    const auto parsed = parse_designmd_file(dir / "DESIGN.md");
    for (const auto& d : parsed.diagnostics) {
        CHECK(d.code != "external-ref-escape");
        CHECK(d.code != "external-ref-missing");
    }
    std::filesystem::remove_all(dir);
}

int main() { return framework_test::run_all(); }
