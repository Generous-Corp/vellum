// design_import_designmd.cpp — DESIGN.md import adapter
//
// Inspired by Google's design.md (Apache-2.0, https://github.com/google-labs-code/design.md).
// Reimplemented in C++; uses yaml-cpp (MIT) for frontmatter parsing. The
// Markdown body is walked with a small hand-rolled `##` section scanner —
// the body section structure is simple enough that a full Markdown parser
// would be overkill and would add an unnecessary dependency.
//
// What this file parses:
//   - YAML frontmatter (between `---` fences) → IR token maps via yaml-cpp.
//   - `## Section` headings in the Markdown body → ordered section list
//     (the section-order lint rule reads this).
//   - Token rows under those body sections → IR token maps. This runs
//     whether or not frontmatter is present; frontmatter wins on conflict
//     and the body only fills gaps. See `parse_body_tokens`.
//
// What this file does NOT do:
//   - Emit a UI tree. DESIGN.md describes a *system*, not a *screen*. The
//     IR root node is left empty (type "frame", no children). The CLI
//     deliberately does not write a ui.js file when the source is
//     designmd; see tools/import-design/pulp_import_design.cpp for the
//     dispatch arm.

#include <vellum/view/design_import.hpp>
#include <vellum/view/theme_contrast.hpp>

#include "design_import_designmd_schema.hpp"
#include "design_ir_helpers.hpp"

#include <yaml-cpp/yaml.h>

#include <choc/text/choc_StringUtilities.h>

#include <algorithm>
#include <cctype>
#include <cmath>
#include <fstream>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <string_view>
#include <unordered_set>
#include <utility>
#include <vector>

namespace vellum::view {

namespace {

// ── Frontmatter extraction ──────────────────────────────────────────────

struct FrontmatterSlice {
    bool present = false;
    std::string yaml_text;
    std::string body;       // markdown after the closing fence
    int yaml_start_line = 1;
};

// Split the input on the leading `---\n` / `\n---\n` fences. If the
// document does not begin with `---` then the whole input is the body.
FrontmatterSlice split_frontmatter(const std::string& markdown) {
    FrontmatterSlice out;
    if (markdown.size() < 4 || markdown.substr(0, 3) != "---" ||
        (markdown[3] != '\n' && markdown[3] != '\r')) {
        out.body = markdown;
        return out;
    }
    // Find the next `---` on its own line.
    size_t start = (markdown[3] == '\r' && markdown.size() > 4 && markdown[4] == '\n')
                       ? 5 : 4;
    std::regex closing(R"((?:^|\n)---[ \t]*(?:\r?\n|$))");
    std::smatch m;
    std::string tail(markdown.begin() + static_cast<std::ptrdiff_t>(start), markdown.end());
    if (!std::regex_search(tail, m, closing)) {
        out.body = markdown;
        return out;
    }
    out.present = true;
    out.yaml_text = tail.substr(0, m.position(0));
    out.yaml_start_line = 2; // frontmatter starts on line 2 (line 1 is the opening ---)
    auto body_start = m.position(0) + m.length(0);
    out.body = tail.substr(static_cast<size_t>(body_start));
    return out;
}

// ── Helpers ─────────────────────────────────────────────────────────────

// Convert a dimension string ("48px", "1.5rem", "0.1em") to a float in px.
// Returns std::nullopt for values that aren't dimensions (e.g. plain strings).
std::optional<float> parse_dimension(const std::string& raw) {
    if (raw.empty() || raw.size() > 64) return std::nullopt;
    static const std::regex re(R"(^\s*(-?\d+(?:\.\d+)?)\s*(px|em|rem)?\s*$)");
    std::smatch m;
    if (!std::regex_match(raw, m, re)) return std::nullopt;
    float value = 0.0f;
    try {
        value = c_stof(m[1].str());
    } catch (const std::exception&) {
        return std::nullopt;
    }
    if (!std::isfinite(value)) return std::nullopt;
    std::string unit = m[2].matched ? m[2].str() : "px";
    if (unit == "em" || unit == "rem") value *= 16.0f; // canonical 1rem == 16px
    if (!std::isfinite(value)) return std::nullopt;
    return value;
}

std::optional<float> parse_duration_seconds(const std::string& raw) {
    static const std::regex re(R"(^\s*(\d+(?:\.\d+)?)\s*ms\s*$)");
    std::smatch m;
    if (!std::regex_match(raw, m, re)) return std::nullopt;
    try {
        const float ms = c_stof(m[1].str());
        return std::isfinite(ms) && ms >= 0.0f ? std::optional<float>(ms / 1000.0f)
                                               : std::nullopt;
    } catch (const std::exception&) {
        return std::nullopt;
    }
}

bool looks_like_hex_color(const std::string& s) {
    if (s.size() < 4 || s[0] != '#') return false;
    for (size_t i = 1; i < s.size(); ++i) {
        if (!std::isxdigit(static_cast<unsigned char>(s[i]))) return false;
    }
    // #RGB, #RGBA, #RRGGBB, #RRGGBBAA per the CSS hex syntax (sizes 4/5/7/9).
    return s.size() == 4 || s.size() == 5 || s.size() == 7 || s.size() == 9;
}

// A DESIGN.md color token is "any valid CSS color string" (spec §Colors):
// hex, named keywords, and functional notations. We do not convert to sRGB
// here — the raw value is preserved for downstream display/export, exactly as
// the upstream spec prescribes — so acceptance is a syntactic predicate. The
// goal is only to recognize a valid CSS color so we don't emit a spurious
// `color-shape` warning for, e.g., `rgb(...)`, `oklch(...)`, or `cornflowerblue`.
bool is_css_functional_color(const std::string& s);

// Split `text` on commas that sit outside any parentheses.
std::vector<std::string> split_top_level_commas(const std::string& text) {
    std::vector<std::string> parts;
    int depth = 0;
    size_t start = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        if (text[i] == '(') ++depth;
        else if (text[i] == ')') --depth;
        else if (text[i] == ',' && depth == 0) {
            parts.push_back(text.substr(start, i - start));
            start = i + 1;
        }
    }
    parts.push_back(text.substr(start));
    return parts;
}

bool is_css_color_text(const std::string& s);

// Parse one weight token such as `30%`. Only an explicit percentage in
// 0%..100% is valid; a bare number gives a wrong blend in a CSS engine.
bool parse_color_mix_weight(const std::string& token, bool& is_weight) {
    static const std::regex numeric(
        R"(^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?(%?)$)");
    std::smatch m;
    is_weight = std::regex_match(token, m, numeric);
    if (!is_weight) return false;
    if (m[1].length() == 0) return false;
    double pct = 0.0;
    try { pct = c_stod(token.substr(0, token.size() - 1)); } catch (const std::exception&) { return false; }
    return pct >= 0.0 && pct <= 100.0;
}

// `in <space>` with an optional `<method> hue` for the polar spaces.
bool is_valid_color_mix_interpolation(const std::string& text) {
    std::vector<std::string> words;
    std::istringstream in(choc::text::toLowerCase(text));
    for (std::string w; in >> w;) words.push_back(w);
    if (words.size() < 2 || words[0] != "in") return false;
    static const std::unordered_set<std::string> rectangular = {
        "srgb", "srgb-linear", "display-p3", "display-p3-linear", "a98-rgb",
        "prophoto-rgb", "rec2020", "lab", "oklab", "xyz", "xyz-d50", "xyz-d65"};
    static const std::unordered_set<std::string> polar = {"hsl", "hwb", "lch", "oklch"};
    static const std::unordered_set<std::string> methods = {
        "shorter", "longer", "increasing", "decreasing"};
    if (words.size() == 2) return rectangular.count(words[1]) || polar.count(words[1]);
    return words.size() == 4 && polar.count(words[1]) && methods.count(words[2]) &&
           words[3] == "hue";
}

// `color-mix(in <space>, <color> [<pct>], <color> [<pct>])`.
bool is_valid_color_mix_argument_list(const std::string& inner) {
    const auto parts = split_top_level_commas(inner);
    if (parts.size() != 3) return false;
    if (!is_valid_color_mix_interpolation(choc::text::trim(parts[0]))) return false;
    for (size_t i = 1; i < 3; ++i) {
        const std::string part = choc::text::trim(parts[i]);
        // Split into top-level whitespace separated tokens.
        std::vector<std::string> tokens;
        std::string current;
        int depth = 0;
        for (char c : part) {
            if (c == '(') ++depth;
            else if (c == ')') --depth;
            if (std::isspace(static_cast<unsigned char>(c)) && depth == 0) {
                if (!current.empty()) tokens.push_back(current);
                current.clear();
            } else {
                current += c;
            }
        }
        if (!current.empty()) tokens.push_back(current);
        if (tokens.empty()) return false;
        bool is_weight = false;
        auto take_weight = [&](size_t index) {
            bool weight = false;
            const bool ok = parse_color_mix_weight(tokens[index], weight);
            is_weight = weight;
            return ok;
        };
        size_t first = 0, last = tokens.size();
        if (tokens.size() > 1) {
            take_weight(tokens.size() - 1);
            if (is_weight) {
                if (!take_weight(tokens.size() - 1)) return false;
                last = tokens.size() - 1;
            } else {
                take_weight(0);
                if (is_weight) {
                    if (!take_weight(0)) return false;
                    first = 1;
                }
            }
        }
        std::string color;
        for (size_t t = first; t < last; ++t) color += (color.empty() ? "" : " ") + tokens[t];
        if (color.empty() || !is_css_color_text(color)) return false;
    }
    return true;
}

bool is_css_functional_color(const std::string& s) {
    auto paren = s.find('(');
    if (paren == std::string::npos || s.empty() || s.back() != ')') return false;
    std::string fn = choc::text::toLowerCase(choc::text::trim(s.substr(0, paren)));
    if (fn == "color-mix")
        return is_valid_color_mix_argument_list(s.substr(paren + 1, s.size() - paren - 2));
    static const std::unordered_set<std::string> fns = {
        "rgb", "rgba", "hsl", "hsla", "hwb",
        "lab", "lch", "oklab", "oklch",
        "color", "color-mix",
    };
    return fns.count(fn) != 0;
}

// Standard CSS Color Module Level 4 named keywords (a W3C-defined open list of
// color names — not vendored upstream code). `transparent` and `currentColor`
// are included as CSS-wide keywords valid in a color position.
bool is_css_named_color(const std::string& s) {
    static const std::unordered_set<std::string> names = {
        "transparent", "currentcolor",
        "aliceblue", "antiquewhite", "aqua", "aquamarine", "azure", "beige",
        "bisque", "black", "blanchedalmond", "blue", "blueviolet", "brown",
        "burlywood", "cadetblue", "chartreuse", "chocolate", "coral",
        "cornflowerblue", "cornsilk", "crimson", "cyan", "darkblue", "darkcyan",
        "darkgoldenrod", "darkgray", "darkgrey", "darkgreen", "darkkhaki",
        "darkmagenta", "darkolivegreen", "darkorange", "darkorchid", "darkred",
        "darksalmon", "darkseagreen", "darkslateblue", "darkslategray",
        "darkslategrey", "darkturquoise", "darkviolet", "deeppink",
        "deepskyblue", "dimgray", "dimgrey", "dodgerblue", "firebrick",
        "floralwhite", "forestgreen", "fuchsia", "gainsboro", "ghostwhite",
        "gold", "goldenrod", "gray", "grey", "green", "greenyellow", "honeydew",
        "hotpink", "indianred", "indigo", "ivory", "khaki", "lavender",
        "lavenderblush", "lawngreen", "lemonchiffon", "lightblue", "lightcoral",
        "lightcyan", "lightgoldenrodyellow", "lightgray", "lightgrey",
        "lightgreen", "lightpink", "lightsalmon", "lightseagreen",
        "lightskyblue", "lightslategray", "lightslategrey", "lightsteelblue",
        "lightyellow", "lime", "limegreen", "linen", "magenta", "maroon",
        "mediumaquamarine", "mediumblue", "mediumorchid", "mediumpurple",
        "mediumseagreen", "mediumslateblue", "mediumspringgreen",
        "mediumturquoise", "mediumvioletred", "midnightblue", "mintcream",
        "mistyrose", "moccasin", "navajowhite", "navy", "oldlace", "olive",
        "olivedrab", "orange", "orangered", "orchid", "palegoldenrod",
        "palegreen", "paleturquoise", "palevioletred", "papayawhip", "peachpuff",
        "peru", "pink", "plum", "powderblue", "purple", "rebeccapurple", "red",
        "rosybrown", "royalblue", "saddlebrown", "salmon", "sandybrown",
        "seagreen", "seashell", "sienna", "silver", "skyblue", "slateblue",
        "slategray", "slategrey", "snow", "springgreen", "steelblue", "tan",
        "teal", "thistle", "tomato", "turquoise", "violet", "wheat", "white",
        "whitesmoke", "yellow", "yellowgreen",
    };
    return names.count(choc::text::toLowerCase(choc::text::trim(s))) != 0;
}

bool looks_like_css_color(const std::string& s) {
    return looks_like_hex_color(s)
        || is_css_functional_color(s)
        || is_css_named_color(s);
}

// A color inside `color-mix()`. A `var(...)` or `env(...)` substitution
// resolves in the browser, so it is accepted here.
bool is_css_color_text(const std::string& s) {
    const std::string lower = choc::text::toLowerCase(choc::text::trim(s));
    if ((lower.compare(0, 4, "var(") == 0 || lower.compare(0, 4, "env(") == 0) &&
        !lower.empty() && lower.back() == ')')
        return true;
    return looks_like_css_color(s);
}

bool is_token_reference(const std::string& s) {
    return s.size() >= 3 && s.front() == '{' && s.back() == '}';
}

std::string reference_path(const std::string& ref) {
    // "{colors.primary}" → "colors.primary"
    return ref.substr(1, ref.size() - 2);
}

// ── Section walker ──────────────────────────────────────────────────────

std::vector<std::string> walk_sections(const std::string& body) {
    std::vector<std::string> sections;
    std::istringstream iss(body);
    std::string line;
    while (std::getline(iss, line)) {
        if (line.size() >= 3 && line[0] == '#' && line[1] == '#' && line[2] != '#') {
            std::string heading = choc::text::trim(line.substr(2));
            if (!heading.empty()) sections.push_back(heading);
        }
    }
    return sections;
}

// ── Diagnostic helpers ──────────────────────────────────────────────────

DesignMdDiagnostic make_diag(DesignMdSeverity sev,
                              std::string code,
                              std::string path,
                              int line,
                              int column,
                              std::string message) {
    DesignMdDiagnostic d;
    d.severity = sev;
    d.code = std::move(code);
    d.path = std::move(path);
    d.line = line;
    d.column = column;
    d.message = std::move(message);
    return d;
}

ImportDiagnosticSeverity to_import_severity(DesignMdSeverity severity) {
    switch (severity) {
        case DesignMdSeverity::info:    return ImportDiagnosticSeverity::info;
        case DesignMdSeverity::warning: return ImportDiagnosticSeverity::warning;
        case DesignMdSeverity::error:   return ImportDiagnosticSeverity::error;
    }
    return ImportDiagnosticSeverity::warning;
}

void mirror_import_diagnostics(DesignMdParseResult& result) {
    result.ir.diagnostics.clear();
    result.ir.diagnostics.reserve(result.diagnostics.size());
    for (const auto& diagnostic : result.diagnostics) {
        ImportDiagnostic imported;
        imported.severity = to_import_severity(diagnostic.severity);
        imported.kind = ImportDiagnosticKind::unsupported_property;
        imported.code = diagnostic.code;
        imported.path = diagnostic.path;
        imported.message = diagnostic.message;
        if (!diagnostic.path.empty()) imported.property = diagnostic.path;
        result.ir.diagnostics.push_back(std::move(imported));
    }
}

DesignMdParseResult finalize_result(DesignMdParseResult result) {
    mirror_import_diagnostics(result);
    return result;
}

int yaml_line(const YAML::Node& node, int fallback) {
    if (!node || !node.Mark().is_null()) {
        // yaml-cpp Marks are 0-based; convert to 1-based.
        if (node && node.Mark().line >= 0) return node.Mark().line + 1;
    }
    return fallback;
}

// ── Top-level token group walkers ───────────────────────────────────────

// Walk one color node at `path`. A color token is either a primitive
// (CSS color string or token reference) or a nested map. Nested maps recurse
// to arbitrary depth, joining segments with `.` so the emitted token key
// matches the `{path.to.token}` reference syntax (e.g. a nested
// `colors.background.light` resolves a `{colors.background.light}` reference).
// DESIGN.md permits 20 nested objects plus the scalar leaf (21 path segments).
void walk_color_node(const std::string& path,
                     const YAML::Node& node,
                     DesignMdParseResult& result,
                     int depth) {
    if (depth > kDesignMdMaxTokenPathSegments) return;
    if (node.IsScalar()) {
        std::string value = node.as<std::string>("");
        if (is_token_reference(value) || looks_like_css_color(value)) {
            result.ir.tokens.colors.emplace(path, value);
        } else {
            result.diagnostics.push_back(make_diag(
                DesignMdSeverity::warning, "color-shape", "colors." + path,
                yaml_line(node, 0), 0,
                "expected a CSS color or token reference; got \"" + value + "\""));
            result.ir.tokens.colors.emplace(path, value);
        }
    } else if (node.IsMap()) {
        for (auto sub = node.begin(); sub != node.end(); ++sub) {
            std::string key = sub->first.as<std::string>("");
            if (key.empty()) continue;
            walk_color_node(path.empty() ? key : path + "." + key,
                            sub->second, result, depth + 1);
        }
    }
}

void walk_colors_map(const YAML::Node& node,
                      DesignMdParseResult& result) {
    if (!node || !node.IsMap()) return;
    for (auto it = node.begin(); it != node.end(); ++it) {
        std::string name = it->first.as<std::string>("");
        if (name.empty()) continue;
        walk_color_node(name, it->second, result, 1);
    }
}

void walk_typography_map(const YAML::Node& node,
                          DesignMdParseResult& result) {
    if (!node || !node.IsMap()) return;
    for (auto it = node.begin(); it != node.end(); ++it) {
        std::string level = it->first.as<std::string>("");
        if (level.empty() || !it->second.IsMap()) continue;
        const std::string prefix = "typography." + level + ".";
        for (auto field = it->second.begin(); field != it->second.end(); ++field) {
            std::string key = field->first.as<std::string>("");
            std::string value = field->second.as<std::string>("");
            if (key.empty()) continue;
            // fontFeature / fontVariation explicitly preserved as strings per spec.
            // fontWeight / fontSize / lineHeight / letterSpacing also flow through
            // as strings; downstream callers (Theme materializer) re-parse them.
            result.ir.tokens.strings.emplace(prefix + key, value);
        }
    }
}

// Walk one `rounded`/`spacing` node. Scalars become dimension tokens named
// `prefix-subpath` (e.g. `rounded-sm`); nested maps recurse up to 20 levels,
// joining deeper segments with `.` so `{spacing.scale.lg}` resolves to the
// `spacing-scale.lg` token via `lookup_dimension`. A `spacing` value may be a
// bare number per spec (e.g. `base: 8`); `parse_dimension`'s unit is optional,
// so a unitless number is read as px. Non-dimension values fall back to strings.
void walk_dimension_node(const std::string& prefix,
                         const std::string& subpath,
                         const YAML::Node& node,
                         DesignMdParseResult& result,
                         int depth) {
    if (depth > kDesignMdMaxTokenPathSegments) return;
    if (node.IsScalar()) {
        std::string raw = node.as<std::string>("");
        std::string token_name = prefix + "-" + subpath;
        if (auto px = parse_dimension(raw)) {
            result.ir.tokens.dimensions.emplace(token_name, *px);
        } else {
            // Per spec: unknown spacing values stored as strings (incl. refs,
            // which resolve_references resolves in a later pass).
            result.ir.tokens.strings.emplace(token_name, raw);
        }
    } else if (node.IsMap()) {
        for (auto sub = node.begin(); sub != node.end(); ++sub) {
            std::string key = sub->first.as<std::string>("");
            if (key.empty()) continue;
            walk_dimension_node(prefix,
                                subpath.empty() ? key : subpath + "." + key,
                                sub->second, result, depth + 1);
        }
    }
}

void walk_dimension_map(const YAML::Node& node,
                         const std::string& prefix,
                         DesignMdParseResult& result) {
    if (!node || !node.IsMap()) return;
    for (auto it = node.begin(); it != node.end(); ++it) {
        std::string key = it->first.as<std::string>("");
        if (key.empty()) continue;
        walk_dimension_node(prefix, key, it->second, result, 1);
    }
}

// Walk one `shadows` node into `shadow-<subpath>` string tokens.
// A shadow value is an opaque CSS shadow string ("0 1px 3px rgba(...)"), not a
// dimension, so every scalar lands in `tokens.strings` — the same slot and the
// same `shadow-` prefix the `## Shadows` body scanner uses, so a token means
// the same thing whichever form authored it. Nested maps recurse and dot-join,
// matching `walk_dimension_node`.
void walk_shadow_node(const std::string& subpath,
                      const YAML::Node& node,
                      DesignMdParseResult& result,
                      int depth) {
    if (depth > kDesignMdMaxTokenPathSegments) return;
    if (node.IsScalar()) {
        result.ir.tokens.strings.emplace("shadow-" + subpath, node.as<std::string>(""));
    } else if (node.IsMap()) {
        for (auto sub = node.begin(); sub != node.end(); ++sub) {
            std::string key = sub->first.as<std::string>("");
            if (key.empty()) continue;
            walk_shadow_node(subpath.empty() ? key : subpath + "." + key,
                             sub->second, result, depth + 1);
        }
    }
}

void walk_shadow_map(const YAML::Node& node,
                     DesignMdParseResult& result) {
    if (!node || !node.IsMap()) return;
    for (auto it = node.begin(); it != node.end(); ++it) {
        std::string key = it->first.as<std::string>("");
        if (key.empty()) continue;
        walk_shadow_node(key, it->second, result, 1);
    }
}

void walk_components_map(const YAML::Node& node,
                          DesignMdParseResult& result) {
    if (!node || !node.IsMap()) return;
    for (auto it = node.begin(); it != node.end(); ++it) {
        std::string comp = it->first.as<std::string>("");
        if (comp.empty() || !it->second.IsMap()) continue;
        const std::string prefix = "components." + comp + ".";
        for (auto field = it->second.begin(); field != it->second.end(); ++field) {
            std::string key = field->first.as<std::string>("");
            std::string value = field->second.as<std::string>("");
            if (key.empty()) continue;
            result.ir.tokens.strings.emplace(prefix + key, value);
        }
    }
}

void walk_motion_map(const YAML::Node& node, DesignMdParseResult& result) {
    if (!node || !node.IsMap()) return;
    for (auto it = node.begin(); it != node.end(); ++it) {
        const std::string name = it->first.as<std::string>("");
        if (name.empty() || !it->second.IsMap()) continue;
        for (auto field = it->second.begin(); field != it->second.end(); ++field) {
            const std::string key = field->first.as<std::string>("");
            const std::string raw = field->second.as<std::string>("");
            if (key == "duration" || key == "delay") {
                if (auto seconds = parse_duration_seconds(raw))
                    result.ir.tokens.dimensions.emplace("motion." + key + "." + name, *seconds);
                else
                    result.diagnostics.push_back(make_diag(
                        DesignMdSeverity::warning, "motion-duration", "motion." + name + "." + key,
                        yaml_line(field->second, 0), 0,
                        "motion " + key + " must use a non-negative millisecond value"));
            } else if (key == "timingFunction") {
                result.ir.tokens.strings.emplace("motion.easing." + name, raw);
            } else {
                result.ir.tokens.strings.emplace("motion." + name + "." + key, raw);
            }
        }
    }
}

bool duplicate_top_level_keys(const std::string& yaml, std::string& duplicate) {
    std::set<std::string> keys;
    std::istringstream in(yaml);
    std::string line;
    while (std::getline(in, line)) {
        if (line.empty() || std::isspace(static_cast<unsigned char>(line.front()))) continue;
        auto hash = line.find('#');
        if (hash != std::string::npos) line.resize(hash);
        auto colon = line.find(':');
        if (colon == std::string::npos) continue;
        auto key = choc::text::trim(line.substr(0, colon));
        if (key.empty() || key.front() == '-') continue;
        if (!keys.insert(key).second) { duplicate = key; return true; }
    }
    return false;
}

std::vector<YAML::Node> fenced_yaml_blocks(const std::string& body,
                                           std::vector<DesignMdDiagnostic>& diagnostics) {
    std::vector<YAML::Node> blocks;
    std::istringstream in(body);
    std::string line, yaml;
    bool fenced = false;
    int line_no = 0;
    while (std::getline(in, line)) {
        ++line_no;
        const auto marker = choc::text::trim(line);
        if (!fenced && (marker == "```yaml" || marker == "```yml")) { fenced = true; yaml.clear(); continue; }
        if (fenced && marker == "```") {
            std::string duplicate;
            if (duplicate_top_level_keys(yaml, duplicate)) {
                diagnostics.push_back(make_diag(DesignMdSeverity::error, "duplicate-top-level-key",
                    duplicate, line_no, 0, "duplicate top-level YAML key `" + duplicate + "`"));
            } else {
                try { blocks.push_back(YAML::Load(yaml)); }
                catch (const YAML::Exception& e) {
                    diagnostics.push_back(make_diag(DesignMdSeverity::error, "yaml-parse", "<yaml-block>",
                        line_no, 0, e.what()));
                }
            }
            fenced = false;
            continue;
        }
        if (fenced) { yaml += line; yaml.push_back('\n'); }
    }
    return blocks;
}

// ── Reference resolution ────────────────────────────────────────────────

std::optional<std::string> lookup_color(const IRTokens& t, const std::string& path) {
    // "colors.primary" → look up "primary" in tokens.colors
    constexpr std::string_view prefix{"colors."};
    if (path.compare(0, prefix.size(), prefix) != 0) return std::nullopt;
    auto it = t.colors.find(path.substr(prefix.size()));
    if (it == t.colors.end()) return std::nullopt;
    return it->second;
}

std::optional<std::string> lookup_dimension(const IRTokens& t, const std::string& path) {
    // "rounded.sm" → tokens.dimensions["rounded-sm"]
    auto dot = path.find('.');
    if (dot == std::string::npos) return std::nullopt;
    std::string token = path.substr(0, dot) + "-" + path.substr(dot + 1);
    auto it = t.dimensions.find(token);
    if (it == t.dimensions.end()) return std::nullopt;
    std::ostringstream oss;
    oss << it->second << "px";
    return oss.str();
}

bool looks_like_group_ref(const std::string& path) {
    // "colors" or "typography" alone, no dot, is a group reference (illegal
    // outside the components section per spec).
    return path.find('.') == std::string::npos;
}

void resolve_references(DesignMdParseResult& result) {
    std::unordered_set<std::string> referenced;
    auto resolve_one = [&](const std::string& value,
                            const std::string& at_path,
                            bool inside_components) -> std::string {
        if (!is_token_reference(value)) return value;
        std::string path = reference_path(value);
        if (looks_like_group_ref(path) && !inside_components) {
            result.diagnostics.push_back(make_diag(
                DesignMdSeverity::warning, "broken-ref", at_path, 0, 0,
                "non-component reference \"" + value + "\" points to a group, not a value"));
            return value;
        }
        // Record any color-token reference we encounter, whether or not
        // it resolves — orphan detection cares about reference INTENT,
        // not just successful resolution. (A consumer that uses
        // `{colors.brand}` with a typo still demonstrates intent for
        // the `brand` token, so we record it, AND lint emits its own
        // broken-ref diagnostic for the typo.)
        constexpr std::string_view colors_prefix{"colors."};
        if (path.compare(0, colors_prefix.size(), colors_prefix) == 0) {
            referenced.insert(path.substr(colors_prefix.size()));
        }
        if (auto v = lookup_color(result.ir.tokens, path))        return *v;
        if (auto v = lookup_dimension(result.ir.tokens, path))    return *v;
        // Typography (composite) refs in components — left as-is for downstream.
        if (path.compare(0, 11, "typography.") == 0 && inside_components) return value;
        result.diagnostics.push_back(make_diag(
            DesignMdSeverity::warning, "broken-ref", at_path, 0, 0,
            "could not resolve token reference \"" + value + "\""));
        return value;
    };

    for (auto& [name, value] : result.ir.tokens.colors) {
        value = resolve_one(value, "colors." + name, false);
    }
    for (auto& [name, value] : result.ir.tokens.strings) {
        const bool comp = name.compare(0, 11, "components.") == 0;
        value = resolve_one(value, name, comp);
    }

    result.referenced_color_tokens.assign(referenced.begin(), referenced.end());
    std::sort(result.referenced_color_tokens.begin(),
               result.referenced_color_tokens.end());
}

} // namespace

// ── Public API ──────────────────────────────────────────────────────────

// ── Body-section token scan ──────────────────────────────────────────────
// Some tools (e.g. Google Stitch brand exports) author DESIGN.md as Markdown
// prose, putting tokens in body tables rather than YAML frontmatter. Scan the
// body sections so those files import a usable token set.
//
// This runs for EVERY document, not just frontmatter-less ones — the caller
// treats it as additive and lets frontmatter win on conflict. Gating it on
// "no frontmatter at all" is what made adding frontmatter to a prose file
// silently drop its body tokens.
//
// Reads the documented design.md structure: recognizes
// `## Colors|Spacing|Border Radius|Shadows` and reads
// `name: value` list items or `| name | value |` table rows. Because a body
// section mixes token rows with prose, each arm below must decide whether a
// value is a TOKEN or a SENTENCE; the per-section value predicates do that.
// `### Light Mode` / `### Dark Mode` subsections route colors to the bare name
// (light/default) or a `<name>.dark` suffix (dark) — the SAME multi-mode
// convention the Figma plugin uses, so dark themes survive into the flat maps.

enum class BodySection { none, colors, spacing, radius, shadows };

std::string strip_md_emphasis(std::string s) {
    s = choc::text::trim(s);
    auto strip_pair = [&](char c) {
        while (s.size() >= 2 && s.front() == c && s.back() == c) {
            s = choc::text::trim(s.substr(1, s.size() - 2));
        }
    };
    strip_pair('*');
    strip_pair('_');
    strip_pair('`');
    return s;
}

std::string normalize_body_name(const std::string& raw) {
    std::string s = choc::text::toLowerCase(strip_md_emphasis(raw));
    std::string out;
    bool last_dash = false;
    for (char c : s) {
        if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-') {
            out += c;
            last_dash = (c == '-');
        } else if (std::isspace(static_cast<unsigned char>(c)) || c == '/') {
            if (!out.empty() && !last_dash) {
                out += '-';
                last_dash = true;
            }
        }
        // drop any other punctuation
    }
    while (!out.empty() && out.back() == '-') out.pop_back();
    return out;
}

std::optional<std::string> first_hex(const std::string& value) {
    for (size_t i = 0; i < value.size(); ++i) {
        if (value[i] != '#') continue;
        size_t j = i + 1;
        while (j < value.size() && std::isxdigit(static_cast<unsigned char>(value[j]))) ++j;
        size_t digits = j - (i + 1);
        if (digits == 3 || digits == 4 || digits == 6 || digits == 8) {
            return value.substr(i, digits + 1);
        }
    }
    return std::nullopt;
}

// Does this cell hold a CSS shadow value rather than prose or a table header?
//
// The guard has to be shape-based, not "contains a digit". A DESIGN.md body
// mixes token tables with prose under the very same `## Shadows` /
// `## Elevation & Depth` heading — "Shadows are diffused and soft (Blur:
// 20px-40px, Opacity: 4-8%)" is a sentence, not a token, yet it is full of
// digits. Anchor on the CSS box-shadow grammar instead: the value opens with
// an offset length, an `inset` keyword, `none`, or a `{token.ref}`. Prose
// opens with a word, so it falls out here.
bool looks_like_css_shadow(const std::string& s) {
    std::string v = choc::text::trim(s);
    if (v.empty()) return false;
    if (is_token_reference(v)) return true;
    std::string lv = choc::text::toLowerCase(v);
    if (lv == "none") return true;
    if (lv.rfind("inset", 0) == 0) return true;
    char c = v.front();
    return std::isdigit(static_cast<unsigned char>(c)) || c == '-' || c == '+' || c == '.';
}

// Split a `name: value` list item or `| name | value |` table row into parts.
// Returns false for blank lines, table separators (---|---), and non-token rows.
bool parse_body_token_line(const std::string& line, std::string& name, std::string& value) {
    std::string t = choc::text::trim(line);
    if (t.empty()) return false;
    if (t.front() == '|') {
        std::vector<std::string> cells;
        std::string cur;
        for (size_t i = 1; i < t.size(); ++i) {
            if (t[i] == '|') {
                cells.push_back(choc::text::trim(cur));
                cur.clear();
            } else {
                cur += t[i];
            }
        }
        if (!choc::text::trim(cur).empty()) cells.push_back(choc::text::trim(cur));
        if (cells.size() < 2) return false;
        bool sep = true;
        for (char c : cells[0] + cells[1]) {
            if (c != '-' && c != ':' && c != ' ') { sep = false; break; }
        }
        if (sep) return false;
        name = cells[0];
        value = cells[1];
        return !name.empty() && !value.empty();
    }
    if (t.front() == '-' || t.front() == '*') {
        std::string rest = choc::text::trim(t.substr(1));
        auto colon = rest.find(':');
        if (colon == std::string::npos) return false;
        name = rest.substr(0, colon);
        value = choc::text::trim(rest.substr(colon + 1));
        return !name.empty() && !value.empty();
    }
    return false;
}

int parse_body_tokens(const std::string& body, DesignMdParseResult& result) {
    BodySection section = BodySection::none;
    std::string mode;  // "", "light", or "dark"
    int emitted = 0;
    std::istringstream iss(body);
    std::string line;
    while (std::getline(iss, line)) {
        std::string t = choc::text::trim(line);
        // `## Section`
        if (t.size() >= 3 && t[0] == '#' && t[1] == '#' && t[2] != '#') {
            std::string h = choc::text::toLowerCase(choc::text::trim(t.substr(2)));
            mode.clear();
            if (h == "colors" || h == "color" || h == "colors" || h == "color palette" || h == "palette")
                section = BodySection::colors;
            else if (h == "spacing" || h == "spacing scale" || h == "space")
                section = BodySection::spacing;
            else if (h == "border radius" || h == "border radii" || h == "radius"
                     || h == "corner radius" || h == "rounded")
                section = BodySection::radius;
            else if (h == "shadows" || h == "shadow" || h == "elevation"
                     || h == "elevation & depth" || h == "elevations")
                section = BodySection::shadows;
            else
                section = BodySection::none;
            continue;
        }
        // `### Subsection` → light/dark mode within the current section
        if (t.size() >= 4 && t[0] == '#' && t[1] == '#' && t[2] == '#' && t[3] != '#') {
            std::string h = choc::text::toLowerCase(choc::text::trim(t.substr(3)));
            if (h.find("dark") != std::string::npos)        mode = "dark";
            else if (h.find("light") != std::string::npos)  mode = "light";
            else                                            mode.clear();
            continue;
        }
        if (section == BodySection::none) continue;

        std::string rawName, rawValue;
        if (!parse_body_token_line(t, rawName, rawValue)) continue;
        std::string name = normalize_body_name(rawName);
        if (name.empty()) continue;

        switch (section) {
            case BodySection::colors: {
                // Only accept rows whose value is actually a color — this also
                // skips table header rows like `| Token | Value |`.
                auto hex = first_hex(rawValue);
                std::string lv = choc::text::toLowerCase(rawValue);
                bool is_func = lv.rfind("rgb", 0) == 0 || lv.rfind("hsl", 0) == 0;
                if (!hex && !is_token_reference(choc::text::trim(rawValue)) && !is_func) break;
                std::string value = hex ? *hex : choc::text::trim(rawValue);
                std::string key = (mode == "dark") ? name + ".dark" : name;
                if (result.ir.tokens.colors.emplace(key, value).second) ++emitted;
                break;
            }
            case BodySection::spacing:
            case BodySection::radius: {
                auto px = parse_dimension(rawValue);
                if (!px) break;  // skip headers / prose without a parseable size
                const std::string prefix = (section == BodySection::spacing) ? "spacing" : "rounded";
                if (result.ir.tokens.dimensions.emplace(prefix + "-" + name, *px).second) ++emitted;
                break;
            }
            case BodySection::shadows: {
                if (!looks_like_css_shadow(rawValue)) break;  // skip headers / prose
                if (result.ir.tokens.strings.emplace("shadow-" + name, choc::text::trim(rawValue)).second) ++emitted;
                break;
            }
            case BodySection::none:
                break;
        }
    }
    return emitted;
}

DesignMdParseResult parse_designmd(const std::string& markdown) {
    DesignMdParseResult result;
    result.ir.source = DesignSource::designmd;
    result.ir.capture_method = "adapter_parse";
    result.ir.source_adapter = "designmd";
    result.ir.source_version = "0.5.0";
    result.ir.root.type = "frame";  // empty container; DESIGN.md has no screen.

    auto slice = split_frontmatter(markdown);
    result.had_frontmatter = slice.present;
    result.sections = walk_sections(slice.body);
    // Keep prose available to round-tripping consumers. Unknown sections are
    // accepted by the 0.5 spec, and Voice & Content Strategy is prose-only.
    {
        std::istringstream prose(slice.body);
        std::string line, heading, content;
        while (std::getline(prose, line)) {
            const auto t = choc::text::trim(line);
            if (t.size() >= 3 && t[0] == '#' && t[1] == '#' && t[2] != '#') {
                if (!heading.empty()) result.prose_sections[heading] = content;
                heading = choc::text::trim(t.substr(2));
                content.clear();
            } else if (!heading.empty()) {
                content += line;
                content.push_back('\n');
            }
        }
        if (!heading.empty()) result.prose_sections[heading] = content;
    }

    // Reject duplicate section headings per spec.
    {
        std::set<std::string> seen;
        for (const auto& s : result.sections) {
            auto key = choc::text::toLowerCase(s);
            if (seen.count(key)) {
                result.diagnostics.push_back(make_diag(
                    DesignMdSeverity::error, "duplicate-section", s, 0, 0,
                    "duplicate section heading \"" + s + "\" — reject per spec"));
            }
            seen.insert(key);
        }
    }

    auto blocks = fenced_yaml_blocks(slice.body, result.diagnostics);
    if (!slice.present && blocks.empty()) {
        int recovered = parse_body_tokens(slice.body, result);
        if (recovered > 0) {
            result.diagnostics.push_back(make_diag(
                DesignMdSeverity::info, "body-tokens", "", 0, 0,
                "no YAML frontmatter; recovered " + std::to_string(recovered) +
                " token(s) from Markdown body sections (Colors/Spacing/Border Radius/Shadows). "
                "Dark-mode colors use a \".dark\" suffix."));
        } else {
            result.diagnostics.push_back(make_diag(
                DesignMdSeverity::info, "no-frontmatter", "", 0, 0,
                "no YAML frontmatter found; emitting empty token set"));
        }
        return finalize_result(std::move(result));
    }

    YAML::Node root;
    try {
        if (slice.present) {
            std::string duplicate;
            if (duplicate_top_level_keys(slice.yaml_text, duplicate)) {
                result.diagnostics.push_back(make_diag(DesignMdSeverity::error, "duplicate-top-level-key",
                    duplicate, slice.yaml_start_line, 0,
                    "duplicate top-level YAML key `" + duplicate + "`"));
            }
            root = YAML::Load(slice.yaml_text);
        } else {
            root = YAML::Node(YAML::NodeType::Map);
        }
        for (const auto& block : blocks) {
            if (!block || !block.IsMap()) continue;
            for (auto it = block.begin(); it != block.end(); ++it) {
                const auto key = it->first.as<std::string>("");
                if (key.empty() || root[key]) {
                    if (!key.empty() && root[key]) result.diagnostics.push_back(make_diag(
                        DesignMdSeverity::error, "duplicate-top-level-key", key, 0, 0,
                        "duplicate top-level YAML key `" + key + "` across DESIGN.md YAML blocks"));
                    continue;
                }
                root[key] = it->second;
            }
        }
    } catch (const YAML::ParserException& e) {
        result.diagnostics.push_back(make_diag(
            DesignMdSeverity::error, "yaml-parse",
            "<frontmatter>",
            e.mark.line + slice.yaml_start_line, e.mark.column + 1,
            e.what()));
        return finalize_result(std::move(result));
    } catch (const YAML::Exception& e) {
        result.diagnostics.push_back(make_diag(
            DesignMdSeverity::error, "yaml-parse", "<frontmatter>", 0, 0, e.what()));
        return finalize_result(std::move(result));
    }

    if (!root || !root.IsMap()) {
        result.diagnostics.push_back(make_diag(
            DesignMdSeverity::error, "yaml-shape", "<frontmatter>", 0, 0,
            "expected a YAML mapping at the top level of frontmatter"));
        return finalize_result(std::move(result));
    }

    // Carry name/description/version through as string tokens.
    if (root["name"])        result.ir.tokens.strings.emplace("name",        root["name"].as<std::string>(""));
    if (root["description"]) result.ir.tokens.strings.emplace("description", root["description"].as<std::string>(""));
    if (root["version"])     result.ir.tokens.strings.emplace("version",     root["version"].as<std::string>(""));

    apply_designmd_frontmatter_schema(root, result);

    walk_colors_map(root["colors"],       result);
    walk_typography_map(root["typography"], result);
    walk_dimension_map(root["rounded"],   "rounded", result);
    walk_dimension_map(root["spacing"],   "spacing", result);
    walk_shadow_map(root["shadows"],      result);
    walk_components_map(root["components"], result);
    walk_motion_map(root["motion"], result);

    // Frontmatter is authoritative, but it is not the ONLY token source: scan
    // the Markdown body too and let it fill gaps the frontmatter left.
    //
    // This is load-bearing, not a convenience. A body `## Shadows` table used
    // to be read only when the document had NO frontmatter at all, so adding
    // frontmatter to a prose-authored DESIGN.md silently dropped every body
    // token — no diagnostic, no warning, an empty shadow set. Sections the
    // frontmatter schema has no key for (shadows before this change) had the
    // body as their only home, which made that loss total and invisible.
    //
    // Precedence needs a normalized comparison, NOT `emplace`. The two sides
    // spell keys differently — `walk_color_node` dot-joins and preserves case
    // (`brand.500`, `Primary`), while `normalize_body_name` lowercases and
    // dash-joins (`brand-500`, `primary`) — so colliding concepts never collide
    // as map keys and `emplace` would never fire. Left alone, a value defined
    // in both forms would emit BOTH spellings with different values into the
    // theme, silently. So: snapshot the frontmatter keys, let the body emit,
    // then drop any body token whose normalized name matches a frontmatter one.
    // Snapshot the frontmatter's OWN keys (verbatim) alongside their normalized
    // forms. Both halves are needed: a token is body-added only if its exact key
    // was absent before the scan, and it is a restatement only if its normalized
    // name matches a frontmatter one. Testing the normalized form alone would
    // delete the frontmatter tokens themselves, since `Primary` normalizes to
    // `primary` and would appear to collide with its own entry.
    // `normalize_body_name` alone is not enough to compare the two spellings:
    // it preserves '.', so a frontmatter `brand.500` stays `brand.500` while the
    // body's `Brand 500` becomes `brand-500`. Canonicalize both by folding every
    // separator ('.', '-', '_') to one form, so the same concept compares equal
    // however it was written.
    auto canonical_key = [](const std::string& raw) {
        std::string s = normalize_body_name(raw);
        std::string out;
        for (char c : s) out += (c == '.' || c == '_') ? '-' : c;
        return out;
    };
    struct KeySnapshot {
        std::set<std::string> verbatim;
        std::set<std::string> canonical;
    };
    auto snapshot = [&](const auto& m) {
        KeySnapshot s;
        for (const auto& [k, v] : m) {
            (void)v;
            s.verbatim.insert(k);
            s.canonical.insert(canonical_key(k));
        }
        return s;
    };
    const auto fm_colors = snapshot(result.ir.tokens.colors);
    const auto fm_dims   = snapshot(result.ir.tokens.dimensions);
    const auto fm_strs   = snapshot(result.ir.tokens.strings);

    int recovered = parse_body_tokens(slice.body, result);

    // Frontmatter wins: erase body-emitted tokens that restate a frontmatter
    // key under the body's normalized spelling.
    int shadowed = 0;
    auto drop_shadowed = [&](auto& m, const KeySnapshot& fm) {
        for (auto it = m.begin(); it != m.end();) {
            const bool added_by_body = fm.verbatim.count(it->first) == 0;
            const bool restates_fm   = fm.canonical.count(canonical_key(it->first)) > 0;
            if (added_by_body && restates_fm) { it = m.erase(it); ++shadowed; } else { ++it; }
        }
    };
    drop_shadowed(result.ir.tokens.colors, fm_colors);
    drop_shadowed(result.ir.tokens.dimensions, fm_dims);
    drop_shadowed(result.ir.tokens.strings, fm_strs);
    recovered -= shadowed;

    if (recovered > 0) {
        result.diagnostics.push_back(make_diag(
            DesignMdSeverity::info, "body-tokens", "", 0, 0,
            "recovered " + std::to_string(recovered) +
            " token(s) from Markdown body sections not covered by frontmatter "
            "(Colors/Spacing/Border Radius/Shadows). Frontmatter wins on conflict; "
            "dark-mode colors use a \".dark\" suffix."));
    }

    // Warn on frontmatter keys outside the DESIGN.md schema. Unknown keys are
    // not an error (the file still imports — known groups are already parsed),
    // but flagging them catches typos like `color:`/`typgrphy:` and signals
    // that a key was silently ignored. (DESIGN.md 0.3.0 added this lint.)
    static const std::unordered_set<std::string> known_keys = {
        "version", "name", "description",
        "omitted", "colors", "typography", "rounded", "spacing", "components", "motion",
        // `shadows` is a Pulp extension, not an upstream 0.5.0 key. The
        // `shadow-*` token namespace already exists (the `## Shadows` body
        // scanner emits into it) but upstream frontmatter has no door to it,
        // so a structured DESIGN.md had no way to declare a shadow at all.
        // Listing it here keeps the extension from self-reporting as a typo.
        "shadows",
    };
    for (auto it = root.begin(); it != root.end(); ++it) {
        std::string key = it->first.as<std::string>("");
        if (key.empty() || known_keys.count(key)) continue;
        result.diagnostics.push_back(make_diag(
            DesignMdSeverity::warning, "unknown-key", key,
            yaml_line(it->first, 0), 0,
            "unrecognized top-level frontmatter key \"" + key +
            "\"; not part of the DESIGN.md schema (ignored)"));
    }

    resolve_references(result);

    return finalize_result(std::move(result));
}

DesignIR parse_designmd_yaml(const std::string& markdown) {
    return parse_designmd(markdown).ir;
}

DesignMdParseResult parse_designmd_file(const std::filesystem::path& path) {
    std::ifstream input(path);
    if (!input) {
        auto result = parse_designmd("");
        result.diagnostics.push_back(make_diag(DesignMdSeverity::error, "file-read", path.string(), 0, 0,
            "could not read DESIGN.md"));
        return finalize_result(std::move(result));
    }
    std::ostringstream buffer;
    buffer << input.rdbuf();
    const std::string markdown = buffer.str();
    auto result = parse_designmd(markdown);
    const auto base = std::filesystem::weakly_canonical(path).parent_path();
    static const std::regex ref(R"(`(@[^`\s]+\.[A-Za-z0-9]+(?:#[^`\s]+)?)`)");
    for (std::sregex_iterator it(markdown.begin(), markdown.end(), ref), end; it != end; ++it) {
        const std::string spec = (*it)[1].str().substr(1);
        const auto hash = spec.find('#');
        const auto target = std::filesystem::weakly_canonical(base / spec.substr(0, hash));
        std::error_code ec;
        const auto rel = std::filesystem::relative(target, base, ec);
        // Compare the first component: a name such as "..notes.md" stays inside,
        // and path::native() is wide on Windows.
        if (ec || rel.empty() || *rel.begin() == "..") {
            result.diagnostics.push_back(make_diag(DesignMdSeverity::error, "external-ref-escape", spec, 0, 0,
                "external reference escapes the DESIGN.md directory"));
            continue;
        }
        if (!std::filesystem::is_regular_file(target, ec)) {
            result.diagnostics.push_back(make_diag(DesignMdSeverity::warning, "external-ref-missing", spec, 0, 0,
                "external reference file does not exist"));
            continue;
        }
        if (hash != std::string::npos) {
            std::ifstream referenced(target);
            std::ostringstream text;
            text << referenced.rdbuf();
            const std::string fragment = spec.substr(hash + 1);
            if ((target.extension() == ".md" || target.extension() == ".markdown") &&
                text.str().find("#" + fragment) == std::string::npos)
                result.diagnostics.push_back(make_diag(DesignMdSeverity::warning, "external-ref-anchor-missing", spec, 0, 0,
                    "external Markdown anchor does not exist"));
            if ((target.extension() == ".html" || target.extension() == ".htm") &&
                text.str().find("id=\"" + fragment + "\"") == std::string::npos)
                result.diagnostics.push_back(make_diag(DesignMdSeverity::warning, "external-ref-anchor-missing", spec, 0, 0,
                    "external HTML anchor does not exist"));
        }
    }
    return finalize_result(std::move(result));
}

// ── Lint, diff, Tailwind export ──────────────────────────────────────────

namespace {

bool parse_hex_color(const std::string& hex, uint32_t& out) {
    if (hex.size() != 7 || hex[0] != '#') return false;
    uint32_t v = 0;
    for (size_t i = 1; i < hex.size(); ++i) {
        char c = hex[i];
        v <<= 4;
        if (c >= '0' && c <= '9')      v |= static_cast<uint32_t>(c - '0');
        else if (c >= 'a' && c <= 'f') v |= static_cast<uint32_t>(10 + (c - 'a'));
        else if (c >= 'A' && c <= 'F') v |= static_cast<uint32_t>(10 + (c - 'A'));
        else return false;
    }
    out = v;
    return true;
}

const std::vector<std::string>& canonical_section_order() {
    static const std::vector<std::string> order = {
        "Overview",
        "Colors",
        "Typography",
        "Layout",
        "Elevation & Depth",
        "Shapes",
        "Voice & Content Strategy",
        "Components",
        "Do's and Don'ts"
    };
    return order;
}

// Match an observed section heading against the canonical list, allowing
// the aliases the spec lists (Brand & Style → Overview, Layout & Spacing
// → Layout, Elevation → Elevation & Depth).
std::string canonical_section_name(const std::string& heading) {
    std::string h = heading;
    for (auto& c : h) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    if (h == "overview" || h == "brand & style")          return "Overview";
    if (h == "colors")                                     return "Colors";
    if (h == "typography")                                 return "Typography";
    if (h == "layout" || h == "layout & spacing")         return "Layout";
    if (h == "elevation" || h == "elevation & depth")     return "Elevation & Depth";
    if (h == "shapes")                                     return "Shapes";
    if (h == "voice & content strategy")                  return "Voice & Content Strategy";
    if (h == "components")                                 return "Components";
    if (h == "do's and don'ts" || h == "dos and don'ts") return "Do's and Don'ts";
    return {};
}

// Extract all `{ref.path}` substrings from a string value. Used by the
// orphaned-tokens rule to find which color tokens are referenced
// somewhere in the components section.
std::vector<std::string> extract_token_refs(const std::string& value) {
    std::vector<std::string> refs;
    size_t i = 0;
    while (i < value.size()) {
        size_t open = value.find('{', i);
        if (open == std::string::npos) break;
        size_t close = value.find('}', open + 1);
        if (close == std::string::npos) break;
        refs.push_back(value.substr(open + 1, close - open - 1));
        i = close + 1;
    }
    return refs;
}

} // namespace

std::vector<DesignMdDiagnostic> lint_designmd(const DesignMdParseResult& parsed) {
    std::vector<DesignMdDiagnostic> out;
    const auto& tokens = parsed.ir.tokens;

    // Carry the parse-time diagnostics forward — broken-ref discovered
    // during parse promotes from warning to error per the spec.
    for (auto d : parsed.diagnostics) {
        if (d.code == "broken-ref") d.severity = DesignMdSeverity::error;
        out.push_back(std::move(d));
    }

    // ── missing-primary (warning) ──────────────────────────────────────
    if (!tokens.colors.empty() && tokens.colors.find("primary") == tokens.colors.end()) {
        out.push_back(make_diag(
            DesignMdSeverity::warning, "missing-primary", "colors", 0, 0,
            "colors defined but no `primary` token — agents will auto-generate one"));
    }

    // ── missing-typography (warning) ───────────────────────────────────
    bool has_typography = false;
    for (const auto& [k, _] : tokens.strings) {
        if (k.rfind("typography.", 0) == 0) { has_typography = true; break; }
    }
    if (!tokens.colors.empty() && !has_typography &&
        !designmd_section_is_omitted(parsed, "typography")) {
        out.push_back(make_diag(
            DesignMdSeverity::warning, "missing-typography", "typography", 0, 0,
            "colors defined but no typography tokens — agents will use default fonts"));
    }

    // ── missing-sections (info) ────────────────────────────────────────
    bool has_rounded = false, has_spacing = false;
    for (const auto& [k, _] : tokens.dimensions) {
        if (k.rfind("rounded-", 0) == 0) has_rounded = true;
        if (k.rfind("spacing-", 0) == 0) has_spacing = true;
    }
    if (!tokens.colors.empty() && !has_rounded &&
        !designmd_section_is_omitted(parsed, "rounded")) {
        out.push_back(make_diag(
            DesignMdSeverity::info, "missing-sections", "rounded", 0, 0,
            "no `rounded` token group present"));
    }
    if (!tokens.colors.empty() && !has_spacing &&
        !designmd_section_is_omitted(parsed, "spacing")) {
        out.push_back(make_diag(
            DesignMdSeverity::info, "missing-sections", "spacing", 0, 0,
            "no `spacing` token group present"));
    }

    // ── token-summary (info) ───────────────────────────────────────────
    {
        std::ostringstream summary;
        summary << "colors=" << tokens.colors.size()
                << " dimensions=" << tokens.dimensions.size()
                << " strings=" << tokens.strings.size();
        out.push_back(make_diag(
            DesignMdSeverity::info, "token-summary", "<root>", 0, 0, summary.str()));
    }

    append_designmd_omitted_findings(parsed, out);

    // ── orphaned-tokens (warning) ─────────────────────────────────────
    // Uses parse-time reference recording rather than post-resolution
    // string scanning. parse_designmd rewrites `{colors.primary}` to
    // its resolved hex value before lint runs, so a post-hoc scan of
    // tokens.strings would see zero refs and flag every used color as
    // orphan. The referenced_color_tokens set captures the references
    // before resolution erases them.
    {
        std::unordered_set<std::string> referenced(
            parsed.referenced_color_tokens.begin(),
            parsed.referenced_color_tokens.end());
        // Also scan tokens.strings for any references that survived
        // resolution (e.g. unresolved or typography composite refs).
        // This is belt-and-suspenders — the parse-time set is the
        // primary signal.
        for (const auto& [k, v] : tokens.strings) {
            for (const auto& ref : extract_token_refs(v)) {
                constexpr std::string_view colors_prefix{"colors."};
                if (ref.compare(0, colors_prefix.size(), colors_prefix) == 0) {
                    referenced.insert(ref.substr(colors_prefix.size()));
                }
            }
        }
        for (const auto& [name, _] : tokens.colors) {
            if (referenced.find(name) == referenced.end()) {
                out.push_back(make_diag(
                    DesignMdSeverity::warning, "orphaned-tokens", "colors." + name, 0, 0,
                    "color token `" + name + "` defined but never referenced by any component"));
            }
        }
    }

    // ── contrast-ratio (warning) ──────────────────────────────────────
    {
        // Walk every component that has both backgroundColor and textColor
        // string-token entries, parse each as a hex, and run them through
        // the WCAG 2.1 helper.
        std::unordered_map<std::string, std::pair<std::string, std::string>> comp_pair;
        for (const auto& [k, v] : tokens.strings) {
            constexpr std::string_view prefix{"components."};
            if (k.compare(0, prefix.size(), prefix) != 0) continue;
            auto rest = k.substr(prefix.size());
            auto dot = rest.find('.');
            if (dot == std::string::npos) continue;
            std::string comp = rest.substr(0, dot);
            std::string prop = rest.substr(dot + 1);
            if (prop == "backgroundColor") comp_pair[comp].first  = v;
            if (prop == "textColor")       comp_pair[comp].second = v;
        }
        for (const auto& [comp, pair] : comp_pair) {
            uint32_t bg_rgb = 0, fg_rgb = 0;
            if (!parse_hex_color(pair.first, bg_rgb)) continue;
            if (!parse_hex_color(pair.second, fg_rgb)) continue;
            auto bg = canvas::Color::hex(bg_rgb);
            auto fg = canvas::Color::hex(fg_rgb);
            float ratio = contrast_ratio(fg, bg);
            if (ratio < 4.5f) {
                std::ostringstream msg;
                msg << "components." << comp << ": text/bg contrast ratio "
                    << ratio << ":1 is below WCAG AA minimum (4.5:1)";
                out.push_back(make_diag(
                    DesignMdSeverity::warning, "contrast-ratio",
                    "components." + comp, 0, 0, msg.str()));
            }
        }
    }

    // ── section-order (warning) ───────────────────────────────────────
    {
        std::vector<std::string> canonical_seen;
        for (const auto& s : parsed.sections) {
            auto canon = canonical_section_name(s);
            if (!canon.empty()) canonical_seen.push_back(canon);
        }
        const auto& order = canonical_section_order();
        std::vector<size_t> indices;
        for (const auto& c : canonical_seen) {
            for (size_t i = 0; i < order.size(); ++i) {
                if (order[i] == c) { indices.push_back(i); break; }
            }
        }
        for (size_t j = 1; j < indices.size(); ++j) {
            if (indices[j] < indices[j - 1]) {
                out.push_back(make_diag(
                    DesignMdSeverity::warning, "section-order",
                    canonical_seen[j], 0, 0,
                    "section \"" + canonical_seen[j] + "\" appears out of canonical order"));
                break;
            }
        }
    }

    return out;
}

DesignMdDiffResult diff_designmd(const DesignMdParseResult& before,
                                  const DesignMdParseResult& after) {
    DesignMdDiffResult result;

    auto diff_map = [](const auto& before_map, const auto& after_map, auto val_eq,
                        DesignMdTokenDiff& out) {
        for (const auto& [k, v] : after_map) {
            auto it = before_map.find(k);
            if (it == before_map.end()) out.added.push_back(k);
            else if (!val_eq(it->second, v)) out.modified.push_back(k);
        }
        for (const auto& [k, _] : before_map) {
            if (after_map.find(k) == after_map.end()) out.removed.push_back(k);
        }
        std::sort(out.added.begin(), out.added.end());
        std::sort(out.removed.begin(), out.removed.end());
        std::sort(out.modified.begin(), out.modified.end());
    };

    diff_map(before.ir.tokens.colors, after.ir.tokens.colors,
              [](const std::string& a, const std::string& b) { return a == b; },
              result.colors);
    diff_map(before.ir.tokens.dimensions, after.ir.tokens.dimensions,
              [](float a, float b) { return std::abs(a - b) < 1e-6f; },
              result.dimensions);
    diff_map(before.ir.tokens.strings, after.ir.tokens.strings,
              [](const std::string& a, const std::string& b) { return a == b; },
              result.strings);

    auto count_problems = [](const std::vector<DesignMdDiagnostic>& diags) {
        int n = 0;
        for (const auto& d : diags) {
            if (d.severity == DesignMdSeverity::error ||
                d.severity == DesignMdSeverity::warning) ++n;
        }
        return n;
    };
    int before_problems = count_problems(lint_designmd(before));
    int after_problems  = count_problems(lint_designmd(after));
    result.regression = after_problems > before_problems;

    return result;
}

// ── Tailwind exporters ─────────────────────────────────────────────────

namespace {

// JSON-escape a string for embedding in the Tailwind v3 output.
std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    for (char c : s) {
        switch (c) {
            case '"':  out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:   out += c;
        }
    }
    return out;
}

// "rounded-sm" → ("rounded", "sm"). Splits on the first hyphen so that
// composite keys like "spacing-x-lg" keep their suffix intact.
std::pair<std::string, std::string> split_prefix_suffix(const std::string& token) {
    auto hyphen = token.find('-');
    if (hyphen == std::string::npos) return {token, {}};
    return {token.substr(0, hyphen), token.substr(hyphen + 1)};
}

} // namespace

namespace {

// Walk tokens.strings for typography fields. Returns a map keyed by
// the Tailwind v3 group name (fontFamily / fontSize / fontWeight /
// lineHeight / letterSpacing) → vector of (typography level, value)
// pairs. Skips fontFeature / fontVariation (no direct Tailwind v3
// theme key; their CSS values are emitted via plain CSS layers, not
// the theme config).
std::unordered_map<std::string, std::vector<std::pair<std::string, std::string>>>
group_typography(const IRTokens& tokens) {
    static const std::unordered_map<std::string, std::string> field_to_tw = {
        {"fontFamily", "fontFamily"},
        {"fontSize", "fontSize"},
        {"fontWeight", "fontWeight"},
        {"lineHeight", "lineHeight"},
        {"letterSpacing", "letterSpacing"},
    };
    constexpr std::string_view prefix{"typography."};
    std::unordered_map<std::string, std::vector<std::pair<std::string, std::string>>> out;
    for (const auto& [k, v] : tokens.strings) {
        if (k.compare(0, prefix.size(), prefix) != 0) continue;
        auto rest = k.substr(prefix.size());           // "<level>.<field>"
        auto dot = rest.find('.');
        if (dot == std::string::npos) continue;
        std::string level = rest.substr(0, dot);
        std::string field = rest.substr(dot + 1);
        auto it = field_to_tw.find(field);
        if (it == field_to_tw.end()) continue;
        out[it->second].emplace_back(level, v);
    }
    for (auto& [_, vec] : out) std::sort(vec.begin(), vec.end());
    return out;
}

} // namespace

std::string export_tailwind_v3_json(const DesignMdParseResult& parsed) {
    const auto& t = parsed.ir.tokens;
    std::ostringstream o;
    o << "{\n  \"colors\": {";
    bool first = true;
    for (const auto& [name, value] : t.colors) {
        if (!first) o << ",";
        o << "\n    \"" << json_escape(name) << "\": \"" << json_escape(value) << "\"";
        first = false;
    }
    o << "\n  },\n  \"borderRadius\": {";
    first = true;
    for (const auto& [name, value] : t.dimensions) {
        auto [prefix, suffix] = split_prefix_suffix(name);
        if (prefix != "rounded") continue;
        if (!first) o << ",";
        o << "\n    \"" << json_escape(suffix) << "\": \"" << value << "px\"";
        first = false;
    }
    o << "\n  },\n  \"spacing\": {";
    first = true;
    for (const auto& [name, value] : t.dimensions) {
        auto [prefix, suffix] = split_prefix_suffix(name);
        if (prefix != "spacing") continue;
        if (!first) o << ",";
        o << "\n    \"" << json_escape(suffix) << "\": \"" << value << "px\"";
        first = false;
    }
    o << "\n  }";

    // Typography mappings. Emit one Tailwind v3 theme group per typography
    // field across all levels. Each group is `{<level>: <value>, ...}`
    // mirroring the shape `@google/design.md`'s `export --format
    // json-tailwind` produces, so downstream tooling can swap implementations.
    auto typo = group_typography(t);
    static const std::vector<std::string> typo_groups{
        "fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing"};
    for (const auto& group : typo_groups) {
        auto it = typo.find(group);
        if (it == typo.end() || it->second.empty()) continue;
        o << ",\n  \"" << group << "\": {";
        bool first_entry = true;
        for (const auto& [level, value] : it->second) {
            if (!first_entry) o << ",";
            o << "\n    \"" << json_escape(level) << "\": \""
              << json_escape(value) << "\"";
            first_entry = false;
        }
        o << "\n  }";
    }

    o << "\n}\n";
    return o.str();
}

namespace {

// A raw line break would end the declaration early. Write each one as the CSS
// escape for a line feed (`\a `), which stays inside the value.
std::string escape_css_line_breaks(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '\r' && i + 1 < s.size() && s[i + 1] == '\n') continue;
        if (s[i] == '\n' || s[i] == '\r') out += "\\a ";
        else out += s[i];
    }
    return out;
}

} // namespace

std::string export_tailwind_v4_css(const DesignMdParseResult& parsed) {
    const auto& t = parsed.ir.tokens;
    std::ostringstream o;
    o << "@theme {\n";
    for (const auto& [name, value] : t.colors) {
        o << "  --color-" << name << ": " << value << ";\n";
    }
    for (const auto& [name, value] : t.dimensions) {
        auto [prefix, suffix] = split_prefix_suffix(name);
        if (prefix == "rounded") o << "  --radius-" << suffix << ": " << value << "px;\n";
        if (prefix == "spacing") o << "  --spacing-" << suffix << ": " << value << "px;\n";
    }
    // Typography → Tailwind v4 token namespaces. `--font-*` for family,
    // `--text-*` for size, `--leading-*` for
    // line-height, `--tracking-*` for letter-spacing, `--font-weight-*`
    // for weight. Matches `@google/design.md`'s `export --format
    // css-tailwind` namespace conventions.
    auto typo = group_typography(t);
    static const std::vector<std::pair<std::string, std::string>> typo_namespaces{
        {"fontFamily", "font"},
        {"fontSize", "text"},
        {"lineHeight", "leading"},
        {"letterSpacing", "tracking"},
        {"fontWeight", "font-weight"},
    };
    for (const auto& [group, ns] : typo_namespaces) {
        auto it = typo.find(group);
        if (it == typo.end()) continue;
        for (const auto& [level, raw] : it->second) {
            const std::string value = group == "fontFamily" ? escape_css_line_breaks(raw) : raw;
            o << "  --" << ns << "-" << level << ": " << value << ";\n";
        }
    }
    o << "}\n";
    return o.str();
}

namespace {

// Reduce a token path to a CSS custom-property name segment.
std::string css_ident(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (char c : s) {
        const auto u = static_cast<unsigned char>(c);
        out += (std::isalnum(u) || c == '_' || c == '-') ? c : '-';
    }
    return out;
}

bool css_name_safe(const std::string& s) {
    return s.find(';') == std::string::npos && s.find('{') == std::string::npos &&
           s.find('}') == std::string::npos && s.find("/*") == std::string::npos &&
           s.find("*/") == std::string::npos && s.find('\n') == std::string::npos &&
           s.find('\r') == std::string::npos;
}

// A custom-property value must stay inside its own declaration: line breaks
// become spaces, and a value with an unquoted `;`, `{` or `}`, a comment
// delimiter, or an unbalanced quote or parenthesis is refused so it cannot
// end the declaration or open a block. Returns false for a refused value.
bool css_value(const std::string& raw, std::string& out) {
    std::string text;
    text.reserve(raw.size());
    for (char c : raw) text += (c == '\n' || c == '\r') ? ' ' : c;
    text = choc::text::trim(text);
    if (text.empty()) return false;
    char quote = 0;
    int depth = 0;
    for (size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        if (c == '\\') { ++i; continue; }
        if (quote) {
            if (c == quote) quote = 0;
            continue;
        }
        if (c == '"' || c == '\'') quote = c;
        else if (c == '(') ++depth;
        else if (c == ')') { if (--depth < 0) return false; }
        else if (c == ';' || c == '{' || c == '}') return false;
        else if (c == '/' && i + 1 < text.size() && text[i + 1] == '*') return false;
        else if (c == '*' && i + 1 < text.size() && text[i + 1] == '/') return false;
    }
    if (quote || depth != 0) return false;
    out = std::move(text);
    return true;
}

} // namespace

std::string export_css_vars(const DesignMdParseResult& parsed, const std::string& prefix) {
    const auto& t = parsed.ir.tokens;
    std::string lead = css_ident(prefix);
    while (!lead.empty() && lead.front() == '-') lead.erase(lead.begin());
    while (!lead.empty() && lead.back() == '-') lead.pop_back();
    if (!lead.empty()) lead += "-";

    std::vector<std::pair<std::string, std::string>> vars;
    auto add = [&](std::string name, const std::string& raw) {
        if (!css_name_safe(name)) return;
        std::string value;
        if (css_value(raw, value)) vars.emplace_back(std::move(name), std::move(value));
    };
    for (const auto& [name, value] : t.colors)
        if (css_name_safe(name)) add("--" + lead + "color-" + css_ident(name), value);
    for (const auto& [name, value] : t.dimensions) {
        const std::string group = split_prefix_suffix(name).first;
        if (name.rfind("motion.", 0) == 0) {
            const auto dot = name.find('.', 7);
            const auto field = name.substr(7, dot == std::string::npos ? 0 : dot - 7);
            const auto token = dot == std::string::npos ? std::string{} : name.substr(dot + 1);
            if (field == "duration" || field == "delay") {
                std::ostringstream v;
                v << value * 1000.0f << "ms";
                if (css_name_safe(name))
                    vars.emplace_back("--" + lead + "motion-" + field + "-" + css_ident(token), v.str());
            }
            continue;
        }
        if (group != "rounded" && group != "spacing") continue;
        std::ostringstream v;
        v << value << "px";
        if (css_name_safe(name)) vars.emplace_back("--" + lead + css_ident(name), v.str());
    }
    constexpr std::string_view typo{"typography."};
    for (const auto& [key, value] : t.strings) {
        if (key.compare(0, typo.size(), typo) == 0) {
            if (css_name_safe(key)) add("--" + lead + "typography-" + css_ident(key.substr(typo.size())), value);
            continue;
        }
        // A spacing or rounded alias such as `{spacing.base}` resolves to a
        // dimension string but stays in the string table.
        if ((key.compare(0, 8, "spacing-") == 0 || key.compare(0, 8, "rounded-") == 0) && css_name_safe(key))
            add("--" + lead + css_ident(key), value);
    }
    std::sort(vars.begin(), vars.end());

    std::ostringstream o;
    o << ":root {\n";
    const std::string* previous = nullptr;
    for (const auto& var : vars) {
        if (previous && *previous == var.first) continue;
        o << "  " << var.first << ": " << var.second << ";\n";
        previous = &var.first;
    }
    o << "}\n";
    return o.str();
}

} // namespace vellum::view
