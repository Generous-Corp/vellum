// Caller-supplied SkSL that declares names Graphite uses for its own
// runtime-effect parameters, drawn on a live offscreen Dawn + Skia Graphite
// surface.
//
// Graphite emits a runtime shader's `main(float2 xy)` as a helper whose
// coordinate parameter is named `pos`. Skia releases before chrome/m158 renamed
// the author's parameter but not the author's locals, so a local `pos` in
// `main` either redefined the parameter (the pipeline failed to compile and the
// null pipeline crashed inside insertRecording) or, in a nested block, shadowed
// the coordinates and rendered black. The linked Skia keeps author locals apart
// from that parameter, so every case here paints a horizontal red ramp,
// r = x / 64, and must match a control shader whose local is named `q`: locals
// named `pos`, `inColor` and `destColor` in `main` and in nested blocks,
// globals and uniforms named `pos`, helper-function locals, and a `main` whose
// own parameter is `pos`. These pin the linked Skia's behaviour, so a Skia
// update that brings the collision back fails here instead of in a user's
// editor. Offscreen only; the executable exits 77 (skipped) when there is no
// Dawn adapter or the adapter composites no shader output.

#include "framework_test.hpp"
#include "gpu_required.hpp"

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <gpu_runtime/gpu_surface.hpp>
#include <vellum/canvas/canvas.hpp>
#include <vellum/render/skia_surface.hpp>

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

using gpu_runtime::GpuSurface;
using vellum::render::SkiaSurface;
namespace canvas = vellum::canvas;

constexpr uint32_t kCell = 64;

struct NamedShader {
    const char* label;
    const char* sksl;
};

// The control: a local that matches no Graphite parameter name.
constexpr NamedShader kControl{
    "control local q",
    "half4 main(float2 xy) { float2 q = xy; return half4(half(q.x / 64.0), 0, 0, 1); }"};

// Each must compile and render exactly like the control.
constexpr NamedShader kNameAlikes[] = {
    {"local pos in main",
     "half4 main(float2 xy) { float2 pos = xy; return half4(half(pos.x / 64.0), 0, 0, 1); }"},
    // A nested `pos` declared before a use of `xy`: if Graphite's coordinate
    // parameter shared the author's scope, the use would bind to this zero
    // local and the ramp would go black.
    {"nested-block pos shadowing xy",
     "half4 main(float2 xy) { half r = 0; { float2 pos = float2(0.0); "
     "r = half(xy.x / 64.0) + half(pos.y); } return half4(r, 0, 0, 1); }"},
    {"local inColor in main",
     "half4 main(float2 xy) { half4 inColor = half4(half(xy.x / 64.0), 0, 0, 1); "
     "return inColor; }"},
    {"local destColor in main",
     "half4 main(float2 xy) { half4 destColor = half4(half(xy.x / 64.0), 0, 0, 1); "
     "return destColor; }"},
    {"nested-block inColor and destColor",
     "half4 main(float2 xy) { half r = 0; { half4 inColor = half4(0); "
     "half4 destColor = half4(0); r = half(xy.x / 64.0) + inColor.r + destColor.r; } "
     "return half4(r, 0, 0, 1); }"},
    {"global const pos read in main",
     "const float2 pos = float2(16.0, 16.0); "
     "half4 main(float2 xy) { return half4(half((xy.x - pos.x + 16.0) / 64.0), 0, 0, 1); }"},
    // A uniform named pos keeps its own (zero) value; Graphite's coordinate
    // parameter does not shadow it.
    {"uniform pos read in main",
     "uniform float2 pos; "
     "half4 main(float2 xy) { return half4(half((xy.x + pos.x) / 64.0), 0, 0, 1); }"},
    {"global pos beside a uniform",
     "uniform float value; float2 pos = float2(16.0, 16.0); "
     "half4 main(float2 xy) { return half4(half((xy.x - pos.x + 16.0) / 64.0), 0, 0, 1); }"},
    {"main parameter named pos",
     "half4 main(float2 pos) { half r = 0; { float2 q = pos; r = half(q.x / 64.0); } "
     "return half4(r, 0, 0, 1); }"},
    {"locals in a helper function",
     "half4 ramp(float2 p) { float2 pos = p; half4 inColor = half4(half(pos.x / 64.0), 0, 0, 1); "
     "half4 destColor = inColor; return destColor; } "
     "half4 main(float2 xy) { return ramp(xy); }"},
};

struct Fixture {
    std::unique_ptr<GpuSurface> gpu;
    std::unique_ptr<SkiaSurface> skia;
};

Fixture make_fixture(uint32_t w, uint32_t h) {
    Fixture f;
    f.gpu = GpuSurface::create_dawn();
    if (!f.gpu)
        return f;
    GpuSurface::Config gpu_config{};
    gpu_config.width = w;
    gpu_config.height = h;
    gpu_config.native_surface_handle = nullptr;
    if (!f.gpu->initialize(gpu_config)) {
        f.gpu.reset();
        return f;
    }
    SkiaSurface::Config skia_config{};
    skia_config.width = w;
    skia_config.height = h;
    skia_config.scale_factor = 1.0f;
    f.skia = SkiaSurface::create(*f.gpu, skia_config);
    return f;
}

struct Frame {
    std::vector<uint8_t> px;
    uint32_t w = 0;
    uint32_t h = 0;
    std::vector<bool> drawn;
};

// Paints every shader into its own kCell-wide column over a blue backdrop, so
// a shader that did not run leaves blue and one that ran leaves a red ramp.
bool paint(Fixture& f, const std::vector<NamedShader>& shaders, Frame& out) {
    if (!f.gpu->begin_frame())
        return false;
    auto* c = f.skia->begin_frame();
    if (!c) {
        f.gpu->end_frame();
        return false;
    }
    c->set_fill_color(canvas::Color::rgba8(0, 0, 255, 255));
    c->fill_rect(0, 0, static_cast<float>(kCell * shaders.size()), kCell);
    canvas::Canvas::ShaderUniforms uniforms{};
    out.drawn.clear();
    for (size_t i = 0; i < shaders.size(); ++i) {
        out.drawn.push_back(c->draw_with_sksl(shaders[i].sksl, static_cast<float>(i * kCell), 0,
                                              kCell, kCell, uniforms));
    }
    f.skia->end_frame();
    f.gpu->end_frame();
    return f.skia->read_current_rgba(out.px, out.w, out.h);
}

const uint8_t* pixel(const Frame& frame, uint32_t x, uint32_t y) {
    return frame.px.data() + (static_cast<size_t>(y) * frame.w + x) * 4;
}

FRAMEWORK_TEST(runtime_effect_locals_named_like_graphites_parameters_render_as_written) {
    std::vector<NamedShader> shaders{kControl};
    for (const auto& s : kNameAlikes)
        shaders.push_back(s);

    for (const auto& s : shaders) {
        if (!canvas::Canvas::compile_sksl(s.sksl).empty())
            std::fprintf(stderr, "  does not compile: %s\n", s.label);
        CHECK(canvas::Canvas::compile_sksl(s.sksl).empty());
    }

    auto f = make_fixture(static_cast<uint32_t>(kCell * shaders.size()), kCell);
    CHECK(f.gpu != nullptr);
    CHECK(f.skia != nullptr);
    if (!f.gpu || !f.skia || !f.skia->is_available())
        return;

    Frame frame;
    CHECK(paint(f, shaders, frame));
    CHECK(frame.w == kCell * shaders.size());
    CHECK(frame.h == kCell);
    if (frame.px.empty() || frame.w != kCell * shaders.size())
        return;

    // The control must have produced the ramp, or the instrument is blind.
    // r = 48 / 64 = 0.75 at the sampled column; blue must be gone.
    const uint8_t* control_mid = pixel(frame, kCell / 2 + kCell / 4, kCell / 2);
    CHECK(frame.drawn[0]);
    CHECK(std::abs(int(control_mid[0]) - 191) <= 3);
    CHECK(control_mid[2] <= 3);
    if (std::abs(int(control_mid[0]) - 191) > 3)
        return;

    for (size_t i = 1; i < shaders.size(); ++i) {
        if (!frame.drawn[i])
            std::fprintf(stderr, "  not drawn: %s\n", shaders[i].label);
        CHECK(frame.drawn[i]);
        for (uint32_t local_x : {8u, 32u, 56u}) {
            const uint32_t x = static_cast<uint32_t>(i * kCell) + local_x;
            const uint8_t* got = pixel(frame, x, kCell / 2);
            // Must match the control column; the blue backdrop means the
            // shader was refused or dropped, black means `pos` shadowed the
            // coordinates.
            const uint8_t* want = pixel(frame, local_x, kCell / 2);
            const bool same = std::abs(int(got[0]) - int(want[0])) <= 1 &&
                              std::abs(int(got[1]) - int(want[1])) <= 1 &&
                              std::abs(int(got[2]) - int(want[2])) <= 1;
            if (!same)
                std::fprintf(stderr, "  %s at x %u: got rgba(%d,%d,%d) want rgba(%d,%d,%d)\n",
                             shaders[i].label, local_x, got[0], got[1], got[2], want[0], want[1],
                             want[2]);
            CHECK(same);
        }
    }
}

FRAMEWORK_TEST(runtime_post_effect_samples_content_and_keeps_a_plain_layer_on_rejection) {
    auto f = make_fixture(3 * kCell, kCell);
    if (!f.gpu || !f.skia || !f.gpu->begin_frame())
        throw std::runtime_error("Could not begin the post-effect readback frame");
    auto* c = f.skia->begin_frame();
    if (!c) throw std::runtime_error("Could not begin the Skia frame");

    constexpr auto source =
        "uniform shader content; uniform half factor;"
        "half4 main(float2 p) { half4 s = content.eval(p); return half4(0, s.r * factor, 0, s.a); }";
    constexpr auto wrong_type =
        "uniform shader content; uniform int factor;"
        "half4 main(float2 p) { return content.eval(p) * half(factor); }";
    const std::vector<canvas::Canvas::NamedUniform> uniforms{{"factor", 1, {1.0f}}};
    for (uint32_t column = 0; column < 3; ++column) {
        const float x = static_cast<float>(column * kCell);
        const bool installed = c->save_layer_with_sksl_post_effect(
            x, 0, kCell, kCell, column != 1 ? source : wrong_type, {}, 0, uniforms);
        CHECK(installed == (column != 1));
        c->set_fill_color(canvas::Color::rgba8(255, 0, 0, 255));
        c->fill_rect(x, 0, kCell, kCell);
        c->restore();
    }
    f.skia->end_frame();
    f.gpu->end_frame();

    Frame frame;
    if (!f.skia->read_current_rgba(frame.px, frame.w, frame.h) ||
        frame.w != 3 * kCell || frame.h != kCell)
        throw std::runtime_error("Could not read the post-effect test pixels");
    const auto* filtered = pixel(frame, kCell / 2, kCell / 2);
    CHECK(filtered[0] < 10 && filtered[1] > 245 && filtered[2] < 10 && filtered[3] > 245);
    const auto* plain = pixel(frame, kCell + kCell / 2, kCell / 2);
    CHECK(plain[0] > 245 && plain[1] < 10 && plain[2] < 10 && plain[3] > 245);
    const auto* recovered = pixel(frame, 2 * kCell + kCell / 2, kCell / 2);
    CHECK(recovered[0] < 10 && recovered[1] > 245 && recovered[2] < 10 && recovered[3] > 245);
}

// The validators build the same effect and bindings a draw builds, without
// drawing, so a rejected source or binding is reported before it replaces a live
// shader. Each rejection here is a rule of the validators or of the checked
// runtime shader: with that rule removed the case returns an empty error.
FRAMEWORK_TEST(runtime_shader_validators_reject_what_a_draw_would_refuse) {
    using canvas::Canvas;
    const Canvas::ShaderDrawOptions options{};
    const auto contains = [](const std::string& text, const char* part) {
        return text.find(part) != std::string::npos;
    };

    // Body shaders.
    CHECK(Canvas::validate_sksl_body("half4 main(float2 p) { return half4(1, 0, 0, 1); }",
                                     options)
              .empty());
    CHECK(!Canvas::validate_sksl_body("half4 main(float2 p) { return ; }", options).empty());
    CHECK(!Canvas::validate_sksl_body("", options).empty());

    // A named uniform whose declared width differs from its count fails the
    // whole shader instead of binding a prefix.
    Canvas::ShaderDrawOptions with_tint;
    Canvas::NamedUniform tint;
    tint.name = "tint";
    tint.count = 4;
    with_tint.named_uniforms.push_back(tint);
    const char* kTintShader =
        "uniform float4 tint; half4 main(float2 p) { return half4(tint); }";
    CHECK(Canvas::validate_sksl_body(kTintShader, with_tint).empty());
    with_tint.named_uniforms[0].count = 2;
    CHECK(contains(Canvas::validate_sksl_body(kTintShader, with_tint), "wrong type or size"));

    // A uniform buffer over 64 KiB.
    CHECK(contains(Canvas::validate_sksl_body(
                       "uniform float4 huge[4097]; "
                       "half4 main(float2 p) { return half4(huge[4096]); }",
                       options),
                   "exceeds 64 KiB"));

    // A child the host cannot bind.
    CHECK(contains(Canvas::validate_sksl_body(
                       "uniform shader missing; half4 main(float2 p) { return missing.eval(p); }",
                       options),
                   "Missing or incompatible"));

    // Chart shaders.
    const Canvas::SDFStyle style{};
    Canvas::ShaderDrawOptions chart_options;
    chart_options.reach = 64.0f;
    CHECK(Canvas::validate_sksl_chart(Canvas::SDFShape::flat_arc,
                                      "half4 shade(PulpChart g) { return half4(1, 0, 0, 1); }",
                                      style, chart_options)
              .empty());
    CHECK(!Canvas::validate_sksl_chart(Canvas::SDFShape::flat_arc,
                                       "half4 shade(PulpChart g) { return ; }", style,
                                       chart_options)
               .empty());
    CHECK(!Canvas::validate_sksl_chart(Canvas::SDFShape::flat_arc, "", style, chart_options)
               .empty());

    // Post effects need exactly one shader child named 'content'.
    const std::vector<Canvas::NamedUniform> none;
    CHECK(Canvas::validate_sksl_post_effect(
              "uniform shader content; half4 main(float2 p) { return content.eval(p); }", 0.0f,
              none)
              .empty());
    CHECK(contains(Canvas::validate_sksl_post_effect(
                       "half4 main(float2 p) { return half4(1); }", 0.0f, none),
                   "named 'content'"));
    CHECK(contains(Canvas::validate_sksl_post_effect(
                       "uniform shader other; half4 main(float2 p) { return other.eval(p); }",
                       0.0f, none),
                   "named 'content'"));
    CHECK(contains(Canvas::validate_sksl_post_effect(
                       "uniform shader content; uniform shader other; "
                       "half4 main(float2 p) { return content.eval(p) * other.eval(p); }",
                       0.0f, none),
                   "exactly one child"));
    CHECK(!Canvas::validate_sksl_post_effect("half4 main(float2 p) { return ; }", 0.0f, none)
               .empty());
    const std::vector<Canvas::NamedUniform> short_tint{{"tint", 2, {0, 0, 0, 0}}};
    CHECK(contains(Canvas::validate_sksl_post_effect(
                       "uniform shader content; uniform float4 tint; "
                       "half4 main(float2 p) { return content.eval(p) * half4(tint); }",
                       0.0f, short_tint),
                   "wrong type or size"));
}

} // namespace

int main() {
    std::string bootstrap_error;
    if (framework_test::gpu_forced_unavailable())
        return framework_test::gpu_unavailable("forced by the required-GPU negative control");
    if (!gpu_runtime::register_native_dawn_bootstrap("framework-test", &bootstrap_error))
        return framework_test::gpu_unavailable("Dawn bootstrap unavailable", bootstrap_error.c_str());
    auto probe = make_fixture(static_cast<uint32_t>(kCell), kCell);
    if (!probe.gpu || !probe.skia || !probe.skia->is_available())
        return framework_test::gpu_unavailable("Dawn/Graphite unavailable on this host");
    if (probe.gpu->adapter_info().backend_type == "Null")
        return framework_test::gpu_unavailable("the Null backend composites no shader output");
    probe.skia.reset();
    probe.gpu.reset();
    return framework_test::run_all();
}
