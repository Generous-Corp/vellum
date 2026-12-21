#include <vellum/view/custom_shader_host.hpp>

#include <vellum/canvas/canvas.hpp>

namespace vellum::view {

void CustomShaderHost::set_custom_shader(std::string sksl) {
    const bool uses_time = canvas::Canvas::sksl_declares_uniform(sksl, "time");
    custom_sksl_ = std::move(sksl);
    shader_uses_time_ = uses_time;
    shader_draw_failure_logged_ = false;
}

void CustomShaderHost::clear_custom_shader() {
    custom_sksl_.clear();
    shader_uses_time_ = false;
}

} // namespace vellum::view
