// Checks that a widget with a custom shader paints exactly its normal body on a
// canvas that cannot run shaders, with no placeholder block left behind it.

#include "framework_test.hpp"

#include <vellum/canvas/recording_canvas.hpp>
#include <vellum/view/canvas_widget.hpp>
#include <vellum/view/chart_shader_presets.hpp>
#include <vellum/view/widgets.hpp>

#include <iterator>
#include <string>
#include <utility>
#include <vector>

namespace {

using vellum::canvas::Canvas;
using vellum::canvas::DrawCommand;
using vellum::canvas::RecordingCanvas;
using vellum::view::CanvasDrawCmd;
using vellum::view::CanvasWidget;
using vellum::view::Fader;
using vellum::view::Knob;

const std::string kBody = "half4 main(float2 p) { return half4(1); }";

// Records like RecordingCanvas but answers for shaders as a CPU backend does:
// the base class paints its placeholder and returns false.
class NoShaderCanvas final : public RecordingCanvas {
public:
    bool accepts_shader_draws() const override { return Canvas::accepts_shader_draws(); }
    bool draw_with_sksl(const std::string& sksl, float x, float y, float w, float h,
                        const ShaderUniforms& uniforms) override {
        return Canvas::draw_with_sksl(sksl, x, y, w, h, uniforms);
    }
};

// Everything one paint put on the canvas, in order.
auto painted(vellum::view::View& view) {
    NoShaderCanvas canvas;
    view.set_bounds({0, 0, 80, 80});
    view.paint(canvas);
    std::vector<std::pair<DrawCommand::Type, std::vector<float>>> out;
    for (const auto& c : canvas.commands())
        out.emplace_back(c.type, std::vector<float>(std::begin(c.f), std::end(c.f)));
    return out;
}

CanvasDrawCmd circle() {
    CanvasDrawCmd shape;
    shape.type = CanvasDrawCmd::Type::draw_sdf;
    shape.text = R"({"shape":"circle"})";
    shape.w = shape.h = 40;
    return shape;
}

FRAMEWORK_TEST(a_knob_with_a_body_shader_paints_only_its_normal_body) {
    Knob plain, shaded;
    shaded.set_custom_shader(kBody);
    CHECK(!painted(plain).empty());
    CHECK(painted(shaded) == painted(plain));
}

FRAMEWORK_TEST(a_knob_with_a_chart_shader_paints_only_its_normal_body) {
    const auto chart = vellum::view::make_chart_shader_preset("bevel");
    CHECK(chart.error.empty());
    Knob plain, shaded;
    shaded.set_chart_shader(chart.sksl, chart.reach);
    CHECK(painted(shaded) == painted(plain));
}

FRAMEWORK_TEST(a_fader_with_a_chart_shader_paints_only_its_normal_body) {
    const auto chart = vellum::view::make_chart_shader_preset("bevel");
    CHECK(chart.error.empty());
    Fader plain, shaded;
    shaded.set_chart_shader(chart.sksl, chart.reach);
    CHECK(!painted(plain).empty());
    CHECK(painted(shaded) == painted(plain));
}

FRAMEWORK_TEST(a_scripted_canvas_draws_the_plain_shape_instead_of_the_shaded_one) {
    CanvasWidget plain, shaded;
    auto shape = circle();
    plain.add_command(shape);
    shape.shader_sksl = kBody;
    shaded.add_command(shape);
    CHECK(!painted(plain).empty());
    CHECK(painted(shaded) == painted(plain));
}

FRAMEWORK_TEST(a_recording_canvas_still_receives_the_shader_draw) {
    Knob knob;
    knob.set_bounds({0, 0, 80, 80});
    knob.set_custom_shader(kBody);
    RecordingCanvas canvas;
    knob.paint(canvas);
    CHECK(canvas.count(DrawCommand::Type::draw_sksl) == 1);

    CanvasWidget scripted;
    scripted.set_bounds({0, 0, 80, 80});
    auto shape = circle();
    shape.shader_sksl = kBody;
    scripted.add_command(shape);
    RecordingCanvas scripted_canvas;
    scripted.paint(scripted_canvas);
    CHECK(scripted_canvas.count(DrawCommand::Type::draw_sksl) == 1);
}

}  // namespace

int main() { return framework_test::run_all(); }
