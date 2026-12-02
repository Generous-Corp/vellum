#include "adapter_probe.hpp"

#include <array>
#include <cstdio>
#include <cstdlib>
#include <string_view>

namespace vellum::gpu_probe {
namespace {

constexpr std::array kSwatches{
    Swatch{"field", 4, 4, kBackground},
    Swatch{"left-card", 30, 30, kLeftCard},
    Swatch{"right-card", 90, 30, kRightCard},
};

bool matches(const Frame& frame, const Swatch& swatch) {
    const std::size_t at = (static_cast<std::size_t>(swatch.y) * frame.width + swatch.x) * 4;
    const int want[3] = {static_cast<int>((swatch.rgb >> 16) & 0xFF),
                         static_cast<int>((swatch.rgb >> 8) & 0xFF),
                         static_cast<int>(swatch.rgb & 0xFF)};
    for (int channel = 0; channel < 3; ++channel) {
        if (std::abs(static_cast<int>(frame.rgba[at + channel]) - want[channel]) >
            kChannelTolerance) {
            return false;
        }
    }
    return true;
}

void append_string(std::string& out, std::string_view text) {
    out += '"';
    for (const char c : text) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (static_cast<unsigned char>(c) < 0x20) {
                    char escaped[8];
                    std::snprintf(escaped, sizeof escaped, "\\u%04x", static_cast<unsigned>(c));
                    out += escaped;
                } else {
                    out += c;
                }
        }
    }
    out += '"';
}

const char* verdict_name(Verdict verdict) {
    switch (verdict) {
        case Verdict::pass: return "pass";
        case Verdict::fail: return "fail";
        case Verdict::unavailable: return "unavailable";
    }
    return "fail";
}

}  // namespace

std::span<const Swatch> swatches() noexcept { return kSwatches; }

Report classify(const graphics::GpuEvidence& evidence, const Frame* frame) {
    Report report;
    report.evidence = evidence;
    const bool frame_usable =
        frame != nullptr && frame->width >= kSceneWidth && frame->height >= kSceneHeight &&
        frame->rgba.size() == static_cast<std::size_t>(frame->width) * frame->height * 4;
    if (frame_usable) {
        for (const auto& swatch : kSwatches) {
            ++report.swatches_checked;
            if (!matches(*frame, swatch)) ++report.swatches_mismatched;
        }
    }
    if (!evidence.available) {
        report.verdict = Verdict::unavailable;
        report.reason = "gpu-unavailable";
    } else if (evidence.fallback) {
        report.verdict = Verdict::fail;
        report.reason = "software-fallback";
    } else if (evidence.adapter.empty()) {
        report.verdict = Verdict::fail;
        report.reason = "empty-adapter";
    } else if (evidence.renderer.empty() || evidence.backend.empty()) {
        report.verdict = Verdict::fail;
        report.reason = "empty-renderer";
    } else if (!frame_usable) {
        report.verdict = Verdict::fail;
        report.reason = "no-frame";
    } else if (report.swatches_mismatched != 0) {
        report.verdict = Verdict::fail;
        report.reason = "oracle-mismatch";
    } else {
        report.verdict = Verdict::pass;
        report.reason = "ok";
    }
    return report;
}

std::string to_json(const Report& report) {
    std::string out = "{\"schema\":\"pulp.gpu-adapter-probe.v1\",\"verdict\":";
    append_string(out, verdict_name(report.verdict));
    out += ",\"reason\":";
    append_string(out, report.reason);
    const auto& e = report.evidence;
    out += ",\"evidence\":{\"available\":";
    out += e.available ? "true" : "false";
    out += ",\"native_surface\":";
    out += e.native_surface ? "true" : "false";
    out += ",\"fallback\":";
    out += e.fallback ? "true" : "false";
    out += ",\"renderer\":";
    append_string(out, e.renderer);
    out += ",\"backend\":";
    append_string(out, e.backend);
    out += ",\"adapter\":";
    append_string(out, e.adapter);
    out += ",\"texture_format\":";
    append_string(out, e.texture_format);
    out += "},\"swatches_checked\":" + std::to_string(report.swatches_checked);
    out += ",\"swatches_mismatched\":" + std::to_string(report.swatches_mismatched);
    out += '}';
    return out;
}

int exit_code(Verdict verdict) noexcept {
    switch (verdict) {
        case Verdict::pass: return 0;
        case Verdict::fail: return 1;
        case Verdict::unavailable: return 2;
    }
    return 1;
}

}  // namespace vellum::gpu_probe
