#include "adapter_probe.hpp"

#include <iostream>
#include <string>

namespace {

namespace probe = vellum::gpu_probe;

int failures = 0;

void check(bool ok, const std::string& what) {
    if (!ok) {
        std::cerr << "FAIL: " << what << '\n';
        ++failures;
    }
}

vellum::graphics::GpuEvidence hardware() {
    vellum::graphics::GpuEvidence e;
    e.available = true;
    e.native_surface = false;
    e.renderer = "Skia Graphite";
    e.backend = "Metal";
    e.adapter = "Apple M-series";
    e.texture_format = "BGRA8Unorm";
    return e;
}

// A frame that draws exactly what the probe scene asks for.
probe::Frame drawn() {
    probe::Frame frame;
    frame.width = probe::kSceneWidth;
    frame.height = probe::kSceneHeight;
    frame.rgba.assign(static_cast<std::size_t>(frame.width) * frame.height * 4, 0);
    auto paint = [&](std::uint32_t x0, std::uint32_t x1, std::uint32_t y0, std::uint32_t y1,
                     std::uint32_t rgb) {
        for (std::uint32_t y = y0; y < y1; ++y) {
            for (std::uint32_t x = x0; x < x1; ++x) {
                const std::size_t at = (static_cast<std::size_t>(y) * frame.width + x) * 4;
                frame.rgba[at] = static_cast<std::uint8_t>(rgb >> 16);
                frame.rgba[at + 1] = static_cast<std::uint8_t>(rgb >> 8);
                frame.rgba[at + 2] = static_cast<std::uint8_t>(rgb);
                frame.rgba[at + 3] = 0xFF;
            }
        }
    };
    paint(0, frame.width, 0, frame.height, probe::kBackground);
    paint(10, 50, 10, 50, probe::kLeftCard);
    paint(70, 110, 10, 50, probe::kRightCard);
    return frame;
}

void expect(const probe::Report& report, probe::Verdict verdict, const std::string& reason,
            const std::string& what) {
    check(report.verdict == verdict, what + ": verdict");
    check(report.reason == reason, what + ": reason '" + report.reason + "', expected '" + reason + "'");
}

}  // namespace

int main() {
    const auto frame = drawn();

    // Every swatch falls inside the area it names.
    for (const auto& swatch : probe::swatches()) {
        check(swatch.x < probe::kSceneWidth && swatch.y < probe::kSceneHeight,
              std::string("swatch ") + swatch.name + " inside the scene");
    }

    auto report = probe::classify(hardware(), &frame);
    expect(report, probe::Verdict::pass, "ok", "a hardware adapter that drew the scene");
    check(report.swatches_checked == 3 && report.swatches_mismatched == 0, "all three swatches checked and matched");
    check(probe::exit_code(report.verdict) == 0, "pass exits 0");

    auto none = hardware();
    none.available = false;
    report = probe::classify(none, nullptr);
    expect(report, probe::Verdict::unavailable, "gpu-unavailable", "no adapter");
    check(probe::exit_code(report.verdict) == 2, "unavailable exits 2");

    auto fallback = hardware();
    fallback.fallback = true;
    expect(probe::classify(fallback, &frame), probe::Verdict::fail, "software-fallback", "a software fallback");

    // The negative control: the same adapter with its name dropped.
    auto unnamed = hardware();
    unnamed.adapter.clear();
    report = probe::classify(unnamed, &frame);
    expect(report, probe::Verdict::fail, "empty-adapter", "an unnamed adapter");
    check(probe::exit_code(report.verdict) == 1, "fail exits 1");

    auto no_backend = hardware();
    no_backend.backend.clear();
    expect(probe::classify(no_backend, &frame), probe::Verdict::fail, "empty-renderer", "an unnamed backend");

    expect(probe::classify(hardware(), nullptr), probe::Verdict::fail, "no-frame", "no captured frame");
    auto short_frame = frame;
    short_frame.rgba.resize(short_frame.rgba.size() - 4);
    expect(probe::classify(hardware(), &short_frame), probe::Verdict::fail, "no-frame", "a truncated frame");

    // A frame that kept only the clear color: the cards never drew.
    auto blank = frame;
    for (std::size_t at = 0; at < blank.rgba.size(); at += 4) {
        blank.rgba[at] = 0x11;
        blank.rgba[at + 1] = 0x18;
        blank.rgba[at + 2] = 0x27;
    }
    report = probe::classify(hardware(), &blank);
    expect(report, probe::Verdict::fail, "oracle-mismatch", "a frame without the cards");
    check(report.swatches_mismatched == 2, "the two card swatches mismatch");

    // Within tolerance passes; one step beyond it fails.
    auto drifted = frame;
    const std::size_t left = (static_cast<std::size_t>(30) * drifted.width + 30) * 4;
    drifted.rgba[left] = static_cast<std::uint8_t>(drifted.rgba[left] + probe::kChannelTolerance);
    expect(probe::classify(hardware(), &drifted), probe::Verdict::pass, "ok", "drift at the tolerance");
    drifted.rgba[left] = static_cast<std::uint8_t>(drifted.rgba[left] + 1);
    expect(probe::classify(hardware(), &drifted), probe::Verdict::fail, "oracle-mismatch", "drift past the tolerance");

    // The report line carries every field diagnose-gpu requires, escaped.
    auto quoted = hardware();
    quoted.adapter = "GPU \"x\"\\n";
    const auto json = probe::to_json(probe::classify(quoted, &frame));
    for (const char* field : {"\"schema\":\"pulp.gpu-adapter-probe.v1\"", "\"verdict\":\"pass\"",
                              "\"reason\":\"ok\"", "\"available\":true", "\"native_surface\":false",
                              "\"fallback\":false", "\"renderer\":\"Skia Graphite\"",
                              "\"backend\":\"Metal\"", "\"adapter\":\"GPU \\\"x\\\"\\\\n\"",
                              "\"texture_format\":\"BGRA8Unorm\"", "\"swatches_checked\":3",
                              "\"swatches_mismatched\":0"}) {
        check(json.find(field) != std::string::npos, std::string("report contains ") + field + " in " + json);
    }
    check(json.find('\n') == std::string::npos, "report is one line");

    if (failures != 0) {
        std::cerr << failures << " check(s) failed\n";
        return 1;
    }
    std::cout << "adapter probe rules: ok\n";
    return 0;
}
