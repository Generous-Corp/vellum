// `vellum design scene`: draws a DesignIR document to a PNG on the CPU and
// reports everything the picture does not carry as authored.

#include "design_ir_renderer.hpp"
#include "design_tool_verbs.hpp"

#include <vellum/graphics/scene_acceptance.hpp>
#include <vellum/graphics/skia_raster_surface.hpp>

#include <choc/text/choc_JSON.h>

#include <cmath>
#include <cstdlib>
#include <iostream>
#include <optional>

namespace vellum::design_tool {
namespace {

void print_scene_usage() {
    std::cout <<
        "Usage: vellum design scene <document.json> --out <image.png>\n"
        "                           [--width <n> --height <n>] [--scale <n>] [--json]\n"
        "\n"
        "Draw a DesignIR document. What the picture does not carry as authored is\n"
        "listed on stderr. A document that cannot be drawn exits 1 and writes nothing.\n"
        "\n"
        "  --out <path>              The PNG to write\n"
        "  --width, --height <n>     Lay the document out at this size, following its\n"
        "                            resize constraints (default: its own size)\n"
        "  --scale <n>               Pixels per unit (default: 1)\n"
        "  --json                    Print the result and the findings as JSON on stdout\n";
}

std::optional<float> positive_number(const std::string& text) {
    char* end = nullptr;
    const float value = std::strtof(text.c_str(), &end);
    if (text.empty() || end != text.c_str() + text.size() || !std::isfinite(value) || value <= 0.0F) return {};
    return value;
}

void print_findings(const std::vector<graphics::LoweringDiagnostic>& findings) {
    for (const auto& found : findings) {
        std::cerr << "[" << graphics::to_string(found.severity) << "] " << found.code << " at "
                  << (found.node_id.empty() ? "<document>" : found.node_id);
        if (!found.property.empty()) std::cerr << " " << found.property;
        std::cerr << ": " << found.message << "\n";
    }
}

choc::value::Value findings_json(const std::vector<graphics::LoweringDiagnostic>& findings) {
    auto list = choc::value::createEmptyArray();
    for (const auto& found : findings) {
        list.addArrayElement(choc::value::createObject(
            "", "severity", std::string(graphics::to_string(found.severity)),
            "disposition", std::string(graphics::to_string(found.disposition)), "code", found.code,
            "node", found.node_id, "property", found.property, "message", found.message));
    }
    return list;
}

}  // namespace

int run_scene(const std::vector<std::string>& rest) {
    std::string input;
    std::string output;
    std::optional<float> width;
    std::optional<float> height;
    float scale = 1.0F;
    bool json = false;
    const auto misused = [](const std::string& why) {
        std::cerr << "vellum design scene: " << why << "\n";
        return 2;
    };
    for (std::size_t i = 0; i < rest.size(); ++i) {
        const auto& argument = rest[i];
        if (argument == "-h" || argument == "--help") { print_scene_usage(); return 0; }
        if (argument == "--json") { json = true; continue; }
        if (argument == "--out" || argument == "--width" || argument == "--height" || argument == "--scale") {
            if (i + 1 >= rest.size()) return misused(argument + " requires a value");
            const auto& value = rest[++i];
            if (argument == "--out") { output = value; continue; }
            const auto number = positive_number(value);
            if (!number) return misused(argument + " must be a positive number, not '" + value + "'");
            if (argument == "--width") width = number;
            else if (argument == "--height") height = number;
            else scale = *number;
        } else if (argument.starts_with("-") || !input.empty()) {
            return misused("unknown argument '" + argument + "'");
        } else {
            input = argument;
        }
    }
    if (input.empty()) return misused("a DesignIR document is required");
    if (output.empty()) return misused("--out is required");
    if (width.has_value() != height.has_value()) return misused("--width and --height go together");

    std::string text;
    if (!read_text_file_checked(input, text)) {
        std::cerr << "Error: cannot read " << input << "\n";
        return 1;
    }
    std::optional<graphics::DesignIrSize> size;
    if (width) size = graphics::DesignIrSize{*width, *height};
    auto lowered = graphics::lower_design_ir_json(text, size);

    std::string error;
    std::vector<std::uint8_t> png;
    if (lowered.scene) {
        const auto add = [&](std::vector<graphics::LoweringDiagnostic> more) {
            for (auto& found : more) lowered.diagnostics.push_back(std::move(found));
        };
        add(graphics::accept_scene(*lowered.scene).diagnostics);
        add(graphics::skia_missing_glyph_diagnostics(*lowered.scene));
        png = graphics::render_skia_raster_png(*lowered.scene, {.scale = scale}, &error);
        if (png.empty()) error = "cannot draw " + input + ": " + error;
        else if (!write_text_file(output, std::string(png.begin(), png.end()))) error = "cannot write " + output;
    } else {
        error = "cannot draw " + input;
    }

    if (json) {
        auto result = choc::value::createObject("", "ok", error.empty());
        if (error.empty()) {
            result.addMember("output", output);
            result.addMember("width", static_cast<double>(lowered.scene->width));
            result.addMember("height", static_cast<double>(lowered.scene->height));
            result.addMember("scale", static_cast<double>(scale));
        } else {
            result.addMember("error", error);
        }
        result.addMember("diagnostics", findings_json(lowered.diagnostics));
        std::cout << choc::json::toString(result, true) << "\n";
    } else {
        print_findings(lowered.diagnostics);
        if (!error.empty()) std::cerr << "Error: " << error << "\n";
        else std::cout << "Drew " << lowered.scene->width << " by " << lowered.scene->height << " at scale "
                       << scale << " -> " << output << " (findings: " << lowered.diagnostics.size() << ")\n";
    }
    return error.empty() ? 0 : 1;
}

}  // namespace vellum::design_tool
