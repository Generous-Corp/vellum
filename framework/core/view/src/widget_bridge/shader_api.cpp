// widget_bridge/shader_api.cpp - shader registrations for WidgetBridge.

#include <vellum/view/widget_bridge.hpp>
#include <vellum/view/chart_shader_presets.hpp>
#include <vellum/view/css_gradient.hpp>
#include <vellum/view/custom_shader_host.hpp>
#include <vellum/view/widgets.hpp>
#include "api_registry.hpp"

#include <string>
#include <string_view>
#include <algorithm>
#include <cmath>
#include <optional>
#include <functional>
#include <cstdint>
#include <sstream>
#include <regex>
#include <vector>

namespace vellum::view {
namespace {

choc::value::Value shader_result(bool success, const std::string& error) {
    auto result = choc::value::createObject("");
    result.addMember("success", choc::value::createBool(success));
    result.addMember("error", choc::value::createString(error));
    return result;
}

using ShaderCanvas = canvas::Canvas;

ShaderCanvas::ShaderDrawOptions shader_options(const CustomShaderHost& host) {
    ShaderCanvas::ShaderDrawOptions options;
    options.geometry = host.shader_geometry();
    options.reach = host.shader_reach();
    options.named_uniforms = host.shader_uniforms();
    for (const auto& binding : host.shader_value_bindings())
        options.named_uniforms.push_back({binding.uniform_name});
    if (host.shader_scope_binding())
        options.data_texture = host.shader_scope_binding()->data;
    return options;
}

std::string validate_chart(const View& view, const std::string& sksl, float chart_reach,
                           ShaderCanvas::ShaderDrawOptions options) {
    const auto shape = widget_chart_shape(view);
    if (!shape) return "Only knobs and faders draw chart shaders";
    options.reach = std::max(options.reach, chart_reach);
    const ShaderCanvas::SDFStyle style = options.geometry ? options.geometry->style
                                                          : ShaderCanvas::SDFStyle{};
    return ShaderCanvas::validate_sksl_chart(*shape, sksl, style, options);
}

std::shared_ptr<ShaderCanvas::ShaderDataTexture> neutral_scope(
    const std::string& name, float neutral) {
    auto data = std::make_shared<ShaderCanvas::ShaderDataTexture>();
    data->name = name;
    data->neutral = neutral;
    data->samples.push_back(neutral);
    data->count = 1;
    return data;
}

bool can_bind_scope(WidgetBridge& bridge, std::string_view error,
                    ShaderCanvas::ShaderDrawOptions options, const auto& validate) {
    if (!error.starts_with("Missing or incompatible runtime shader child")) return false;
    bool found = false;
    bridge.visit_value_channels([&](ValueChannelSet* channels) {
        if (!channels) return;
        for (const auto& info : channels->infos()) {
            if (info.shape != ValueChannelShape::vector) continue;
            options.data_texture = neutral_scope(info.name, info.neutral);
            if (validate(options).empty()) {
                found = true;
                return;
            }
        }
    });
    return found;
}

std::string validate_installed_shaders(const View& view, const CustomShaderHost& host,
                                       const ShaderCanvas::ShaderDrawOptions& options) {
    if (host.has_custom_shader()) {
        auto error = ShaderCanvas::validate_sksl_body(host.custom_shader(), options);
        if (!error.empty()) return error;
    }
    if (!host.chart_shader().empty())
        return validate_chart(view, host.chart_shader(), host.chart_reach(), options);
    return {};
}

std::optional<int> declared_uniform_arity(const std::string& sksl,
                                          const std::string& name) {
    static const std::regex declaration(
        R"(\buniform\s+(float|float2|float3|float4|half|half2|half3|half4)\s+([A-Za-z_][A-Za-z0-9_]*))");
    for (std::sregex_iterator it(sksl.begin(), sksl.end(), declaration), end;
         it != end; ++it) {
        if ((*it)[2].str() != name) continue;
        const auto type = (*it)[1].str();
        return type.back() >= '2' && type.back() <= '4'
                   ? static_cast<int>(type.back() - '0')
                   : 1;
    }
    return std::nullopt;
}

bool reserved_shader_uniform(std::string_view name) {
    if (name.rfind("pulp_", 0) == 0) return true;
    static constexpr std::string_view fixed[] = {
        "resolution", "value", "time", "accentColor", "bgColor",
        "trackColor", "fillColor", "thumbColor",
    };
    return std::find(std::begin(fixed), std::end(fixed), name) != std::end(fixed);
}

std::optional<canvas::Canvas::ShaderGeometry>
parse_shader_geometry(const choc::value::ValueView& options) {
    if (!options.isObject() || !options.hasObjectMember("geometry")) return std::nullopt;
    const auto& value = options["geometry"];
    canvas::Canvas::ShaderGeometry geometry;
    if (value.isString()) {
        const auto name = value.getWithDefault<std::string>("");
        if (name != "auto") return std::nullopt;
        geometry.shape = canvas::Canvas::SDFShape::flat_arc;
    } else if (value.isObject()) {
        const auto shape = value.hasObjectMember("shape")
                               ? value["shape"].getWithDefault<std::string>("flat_arc")
                               : "flat_arc";
        const std::pair<const char*, canvas::Canvas::SDFShape> shapes[] = {
            {"rect", canvas::Canvas::SDFShape::rect},
            {"circle", canvas::Canvas::SDFShape::circle},
            {"rounded_rect", canvas::Canvas::SDFShape::rounded_rect},
            {"diamond", canvas::Canvas::SDFShape::diamond},
            {"squircle", canvas::Canvas::SDFShape::squircle},
            {"triangle", canvas::Canvas::SDFShape::triangle},
            {"flat_arc", canvas::Canvas::SDFShape::flat_arc},
            {"ring", canvas::Canvas::SDFShape::ring},
            {"stadium", canvas::Canvas::SDFShape::stadium},
            {"cross", canvas::Canvas::SDFShape::cross},
            {"flat_segment", canvas::Canvas::SDFShape::flat_segment},
            {"rounded_segment", canvas::Canvas::SDFShape::rounded_segment},
            {"arc", canvas::Canvas::SDFShape::arc},
            {"quadratic_bezier", canvas::Canvas::SDFShape::quadratic_bezier},
        };
        bool found = false;
        for (const auto& candidate : shapes) {
            if (shape == candidate.first) {
                geometry.shape = candidate.second;
                found = true;
                break;
            }
        }
        if (!found) return std::nullopt;
        auto number = [&](const char* key, float fallback) {
            return value.hasObjectMember(key)
                       ? static_cast<float>(value[key].getWithDefault<double>(fallback))
                       : fallback;
        };
        geometry.style.corner_radius = number("cornerRadius", geometry.style.corner_radius);
        geometry.style.stroke_width = number("strokeWidth", geometry.style.stroke_width);
        geometry.style.arc_start = number("arcStart", geometry.style.arc_start);
        geometry.style.arc_sweep = number("arcSweep", geometry.style.arc_sweep);
        geometry.style.inner_radius = number("innerRadius", geometry.style.inner_radius);
        geometry.style.squircle_power = number("squirclePower", geometry.style.squircle_power);
        geometry.style.arm_width = number("armWidth", geometry.style.arm_width);
        geometry.style.bezier_cx = number("bezierCX", geometry.style.bezier_cx);
        geometry.style.bezier_cy = number("bezierCY", geometry.style.bezier_cy);
    } else {
        return std::nullopt;
    }
    return geometry;
}

struct GeometryValidation {
    std::string error;
    std::uint64_t topology_hash = 1469598103934665603ull;
    int leaves = 0;
    int max_depth = 0;
};

GeometryValidation validate_geometry_tree(const choc::value::ValueView& root) {
    GeometryValidation result;
    auto mix = [&](std::string_view text) {
        for (const auto c : text) {
            result.topology_hash ^= static_cast<std::uint8_t>(c);
            result.topology_hash *= 1099511628211ull;
        }
    };
    std::function<void(const choc::value::ValueView&, int, bool)> visit =
        [&](const choc::value::ValueView& node, int depth, bool right_child) {
            if (!result.error.empty()) return;
            result.max_depth = std::max(result.max_depth, depth);
            if (depth > 8) {
                result.error = "Shader geometry exceeds maximum depth 8";
                return;
            }
            if (!node.isObject()) {
                result.error = "Each shader geometry node must be an object";
                return;
            }
            if (right_child && node.hasObjectMember("op")) {
                result.error = "Shader geometry must be left-leaning; right child may not be a composite";
                return;
            }
            if (node.hasObjectMember("shape")) {
                const auto shape = node["shape"].getWithDefault<std::string>("");
                if (shape.empty()) {
                    result.error = "Shader geometry leaf shape must not be empty";
                    return;
                }
                ++result.leaves;
                if (result.leaves > 16) {
                    result.error = "Shader geometry exceeds maximum of 16 leaves";
                    return;
                }
                mix("leaf:"); mix(shape);
                return;
            }
            if (!node.hasObjectMember("op") || !node.hasObjectMember("children") ||
                !node["children"].isArray() || node["children"].size() != 2) {
                result.error = "Composite shader geometry needs an op and exactly two children";
                return;
            }
            const auto op = node["op"].getWithDefault<std::string>("");
            if (op != "union" && op != "intersect" && op != "subtract" &&
                op != "smoothUnion" && op != "smoothSubtract") {
                result.error = "Unknown shader geometry operator '" + op + "'";
                return;
            }
            mix("op:"); mix(op);
            visit(node["children"][0], depth + 1, false);
            visit(node["children"][1], depth + 1, true);
        };
    visit(root, 1, false);
    return result;
}

std::string geometry_number(const choc::value::ValueView& node, const char* key,
                            double fallback) {
    const auto value = node.hasObjectMember(key)
                           ? node[key].getWithDefault<double>(fallback)
                           : fallback;
    std::ostringstream out;
    out.setf(std::ios::scientific);
    out.precision(8);
    out << value;
    return out.str();
}

std::string emit_geometry_expression(
    const choc::value::ValueView& node, std::string& error,
    std::vector<canvas::Canvas::NamedUniform>* leaf_uniforms = nullptr,
    std::uint32_t* leaf_index = nullptr) {
    if (node.hasObjectMember("shape")) {
        const auto shape = node["shape"].getWithDefault<std::string>("");
        const auto index = leaf_index ? (*leaf_index)++ : 0;
        const auto prefix = "pulp_leaf" + std::to_string(index) + "_";
        auto number = [&](const char* key, float fallback) {
            const auto value = node.hasObjectMember(key)
                                   ? static_cast<float>(node[key].getWithDefault<double>(fallback))
                                   : fallback;
            if (leaf_uniforms) {
                canvas::Canvas::NamedUniform uniform;
                uniform.name = prefix + key;
                uniform.count = 1;
                uniform.v[0] = value;
                leaf_uniforms->push_back(std::move(uniform));
            }
            return value;
        };
        const auto x = number("x", 0.0f);
        const auto y = number("y", 0.0f);
        const auto w = number("w", 0.0f);
        const auto h = number("h", 0.0f);
        const auto corner_radius = number("cornerRadius", 0.0f);
        const auto inner_radius = number("innerRadius", 0.5f);
        const auto arc_start = number("arcStart", 0.0f);
        const auto arc_sweep = number("arcSweep", 4.712f);
        const auto squircle_power = number("squirclePower", 4.0f);
        const auto arm_width = number("armWidth", 0.3f);
        const auto bezier_cx = number("bezierCX", 0.0f);
        const auto bezier_cy = number("bezierCY", -1.0f);
        (void)x; (void)y; (void)w; (void)h; (void)corner_radius;
        (void)inner_radius; (void)arc_start; (void)arc_sweep;
        (void)squircle_power; (void)arm_width; (void)bezier_cx; (void)bezier_cy;
        const auto px = "(p - float2((" + prefix + "x+" + prefix + "w*0.5)-resolution.x*0.5, (" +
                        prefix + "y+" + prefix + "h*0.5)-resolution.y*0.5))";
        if (shape == "circle")
            return "sdCircle(" + px + ", min(" + prefix + "w," + prefix + "h)*0.5)";
        if (shape == "rect")
            return "sdBox(" + px + ", float2(" + prefix + "w*0.5," + prefix + "h*0.5))";
        if (shape == "rounded_rect")
            return "sdRoundBox(" + px + ", float2(" + prefix + "w*0.5," + prefix + "h*0.5), " +
                   prefix + "cornerRadius)";
        if (shape == "diamond")
            return "sdDiamond(" + px + ", min(" + prefix + "w," + prefix + "h)*0.5)";
        if (shape == "squircle")
            return "sdSquircle(" + px + ", float2(" + prefix + "w*0.5," + prefix + "h*0.5), " +
                   prefix + "squirclePower)";
        if (shape == "triangle")
            return "sdTriangle(" + px + ", min(" + prefix + "w," + prefix + "h)*0.5)";
        if (shape == "ring")
            return "sdRing(" + px + ", min(" + prefix + "w," + prefix + "h)*0.5, min(" + prefix + "w," +
                   prefix + "h)*0.5*" + prefix + "innerRadius)";
        if (shape == "stadium")
            return "sdStadium(" + px + ", float2(" + prefix + "w*0.5," + prefix + "h*0.5))";
        if (shape == "cross")
            return "sdCross(" + px + ", float2(" + prefix + "w*0.5," + prefix + "h*0.5), " +
                   prefix + "armWidth)";
        if (shape == "flat_segment")
            return "sdFlatSegment(" + px + ", float2(" + prefix + "w*0.5," + prefix + "h*0.5))";
        if (shape == "rounded_segment")
            return "sdRoundedSegment(" + px + ", " + prefix + "w*0.5, " + prefix + "h)";
        if (shape == "flat_arc" || shape == "arc")
            return "sdFlatArc(" + px + ", min(" + prefix + "w," + prefix + "h)*0.5, min(" + prefix + "w," + prefix + "h)*0.5*" +
                   prefix + "innerRadius, " + prefix + "arcStart, " + prefix + "arcSweep)";
        if (shape == "quadratic_bezier")
            return "sdQuadBezier(" + px + ", float2(-" + prefix + "w*0.5,0), float2(" +
                   prefix + "bezierCX*" + prefix + "w*0.5," + prefix + "bezierCY*" + prefix + "h*0.5), float2(" +
                   prefix + "w*0.5,0), " + prefix + "h)";
        error = "Unsupported shader geometry leaf shape '" + shape + "'";
        return {};
    }
    const auto op = node["op"].getWithDefault<std::string>("");
    const auto left = emit_geometry_expression(node["children"][0], error, leaf_uniforms, leaf_index);
    const auto right = emit_geometry_expression(node["children"][1], error, leaf_uniforms, leaf_index);
    if (!error.empty()) return {};
    if (op == "union") return "min(" + left + "," + right + ")";
    if (op == "intersect") return "max(" + left + "," + right + ")";
    if (op == "subtract") return "max(" + left + ",-((" + right + ")))";
    const auto k = geometry_number(node, "k", 0.0);
    if (op == "smoothUnion")
        return "pulp_smooth_union(" + left + "," + right + "," + k + ")";
    if (op == "smoothSubtract")
        return "pulp_smooth_subtract(" + left + "," + right + "," + k + ")";
    error = "Unknown shader geometry operator '" + op + "'";
    return {};
}

// Reads a chart preset's options object. Every key is optional; a key that is
// present but unreadable is an error rather than a silent default, so a typo'd
// colour does not quietly paint the preset's default grey.
std::string parse_chart_preset_options(const choc::value::ValueView& value,
                                       ChartShaderPresetOptions& out) {
    if (value.isVoid())
        return {};
    if (!value.isObject())
        return "Chart preset options must be an object";
    std::string error;
    value.visitObjectMembers([&](std::string_view key, const choc::value::ValueView& v) {
        if (!error.empty())
            return;
        const std::string name(key);
        auto number = [&](float& slot) {
            if (!v.isInt() && !v.isFloat())
                error = "Chart preset option '" + name + "' must be a number";
            else
                slot = static_cast<float>(v.getWithDefault<double>(0.0));
        };
        auto color = [&](canvas::Color& slot) {
            const auto text = v.isString() ? v.getWithDefault<std::string>("") : std::string();
            if (!css_color_syntax_supported(text))
                error = "Chart preset option '" + name + "' must be a CSS colour string";
            else
                slot = parse_css_color(text);
        };
        if (name == "color")
            color(out.color);
        else if (name == "accent")
            color(out.accent);
        else if (name == "light")
            number(out.light_angle_deg);
        else if (name == "elevation")
            number(out.light_elevation_deg);
        else if (name == "bevelWidth")
            number(out.bevel_width);
        else if (name == "intensity")
            number(out.intensity);
        else if (name == "sigma")
            number(out.glow_sigma);
        else if (name == "pressed") {
            if (!v.isBool())
                error = "Chart preset option 'pressed' must be a boolean";
            else
                out.pressed = v.getWithDefault<bool>(false);
        } else if (name == "profile") {
            if (!v.isString() ||
                !parse_chart_profile(v.getWithDefault<std::string>(""), out.profile))
                error = "Chart preset option 'profile' must be 'round', 'flat' or 'chamfer'";
        } else {
            error = "Unknown chart preset option '" + name + "'";
        }
    });
    return error;
}

} // namespace

std::string WidgetBridge::shader_reload_failure() {
    if (!shader_reload_error_.empty()) return shader_reload_error_;
    for (const auto& [id, pending] : pending_scope_shaders_) {
        if (const auto* v = widget(id);
            v && pending.instance_id == v->import_binding_instance_id())
            return "Shader for widget '" + id + "' requires a scope binding";
    }
    return {};
}

void BridgeRegistrars::register_shader_widget_api(WidgetBridge& self) {
    BridgeApiContext api{self.engine_};

    // compileShader(sksl_code) -> {success: bool, error: string}
    // Validates SkSL shader code by actually compiling via SkRuntimeEffect.
    register_bridge_function(api, "compileShader", [](choc::javascript::ArgumentList args) {
        auto code = args.get<std::string>(0, "");
        if (code.empty()) return shader_result(false, "Empty shader code");
        auto error = canvas::Canvas::compile_sksl(code);
        return shader_result(error.empty(), error);
    });

    const auto reject = [&self](const std::string& error) {
        self.record_shader_reload_error(error);
        return shader_result(false, error);
    };

    const auto pending_for = [&self](const std::string& id, const View& v)
        -> WidgetBridge::PendingScopeShaders& {
        auto& pending = self.pending_scope_shaders_[id];
        if (pending.instance_id != v.import_binding_instance_id())
            pending = {.instance_id = v.import_binding_instance_id()};
        return pending;
    };
    const auto clear_pending = [&self](const std::string& id, bool body) {
        auto it = self.pending_scope_shaders_.find(id);
        if (it == self.pending_scope_shaders_.end()) return;
        (body ? it->second.body : it->second.chart).clear();
        if (it->second.body.empty() && it->second.chart.empty())
            self.pending_scope_shaders_.erase(it);
    };

    // setWidgetShader(id, skslCode) -> {success: bool, error: string}
    //
    // Compile and construct the candidate before changing the live widget.
    register_bridge_function(api, "setWidgetShader", [&self, reject, pending_for, clear_pending](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto sksl = args.get<std::string>(1, "");
        const bool has_options = args.numArgs >= 3 && args[2] != nullptr;

        auto* v = self.widget(id);
        if (!v) return reject("No widget with id '" + id + "'");

        auto* host = dynamic_cast<CustomShaderHost*>(v);
        if (!host)
            return reject(
                "Widget '" + id + "' does not support custom shaders");

        if (sksl.empty())
            return reject(
                "Empty shader code. Use clearWidgetShader() to remove a shader");

        std::optional<canvas::Canvas::ShaderGeometry> geometry;
        float reach = 0.0f;
        if (has_options) {
            const auto& options = *args[2];
            if (!options.isObject()) return reject("Shader options must be an object");
            if (options.hasObjectMember("reach")) {
                reach = static_cast<float>(options["reach"].getWithDefault<double>(0.0));
                if (!std::isfinite(reach) || reach < 0.0f)
                    return reject("Shader reach must be finite and non-negative");
            }
            if (options.hasObjectMember("geometry")) {
                geometry = parse_shader_geometry(options);
                if (!geometry)
                    return reject("Invalid shader geometry; expected auto or a supported shape object");
            }
            if (options.hasObjectMember("feather") && options["feather"].isObject() &&
                options["feather"].hasObjectMember("sigma")) {
                const auto& feather = options["feather"];
                const float sigma = static_cast<float>(
                    feather["sigma"].getWithDefault<double>(0.0));
                if (!std::isfinite(sigma) || sigma < 0.0f)
                    return reject("Feather sigma must be finite and non-negative");
                reach = std::max(reach, std::ceil(3.0f * sigma));
                if (geometry) {
                    geometry->style.feather_sigma = sigma;
                    const auto curve = feather.hasObjectMember("curve")
                                           ? feather["curve"].getWithDefault<std::string>("gaussian")
                                           : "gaussian";
                    geometry->style.feather_curve = curve == "linear" ? 1 : 0;
                    const auto mode = feather.hasObjectMember("mode")
                                          ? feather["mode"].getWithDefault<std::string>("uniform")
                                          : "uniform";
                    static constexpr const char* modes[] = {
                        "uniform", "glow", "inner", "outer", "inset", "radial", "sweep"};
                    geometry->style.feather_mode = 0;
                    for (int i = 0; i < 7; ++i)
                        if (mode == modes[i]) geometry->style.feather_mode = i;
                }
            }
        }
        if (!geometry && sksl.find("PulpFragment shade") != std::string::npos) {
            geometry.emplace();
            geometry->shape = ShaderCanvas::SDFShape::flat_arc;
        }
        auto options = shader_options(*host);
        options.geometry = geometry;
        options.reach = reach;
        const auto validate = [&](const auto& candidate_options) {
            auto error = ShaderCanvas::validate_sksl_body(sksl, candidate_options);
            if (error.empty() && !host->chart_shader().empty())
                error = validate_chart(*v, host->chart_shader(), host->chart_reach(), candidate_options);
            return error;
        };
        if (auto error = validate(options); !error.empty()) {
            if (!can_bind_scope(self, error, options, validate)) return reject(error);
            auto& pending = pending_for(id, *v);
            pending.body = std::move(sksl);
            pending.geometry = std::move(geometry);
            pending.reach = reach;
            return shader_result(true, "");
        }
        clear_pending(id, true);
        host->set_custom_shader(std::move(sksl));
        host->set_shader_geometry(std::move(geometry));
        host->set_shader_reach(reach);
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "setWidgetShaderGeometry", [&self, reject](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        if (args.numArgs < 2 || args[1] == nullptr)
            return reject("Shader geometry must be an object");
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host)
            return reject(v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        const auto validation = validate_geometry_tree(*args[1]);
        if (!validation.error.empty()) return reject(validation.error);
        std::string expression_error;
        canvas::Canvas::ShaderGeometry geometry;
        std::uint32_t leaf_index = 0;
        geometry.sdf_expression = emit_geometry_expression(*args[1], expression_error,
                                                            &geometry.leaf_uniforms,
                                                            &leaf_index);
        if (!expression_error.empty()) return reject(expression_error);
        geometry.leaf_count = leaf_index;
        geometry.topology_hash = validation.topology_hash;
        auto options = shader_options(*host);
        options.geometry = geometry;
        if (auto error = validate_installed_shaders(*v, *host, options); !error.empty())
            return reject(error);
        host->set_shader_geometry_spec(choc::json::toString(*args[1], false),
                                       validation.topology_hash);
        host->set_shader_geometry(std::move(geometry));
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "setWidgetShaderChart", [&self, reject, pending_for, clear_pending](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto sksl = args.get<std::string>(1, "");
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host) return reject(v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        const auto options = shader_options(*host);
        const auto validate = [&](const auto& candidate_options) {
            return validate_chart(*v, sksl, 0.0f, candidate_options);
        };
        if (auto error = validate(options); !error.empty()) {
            if (!can_bind_scope(self, error, options, validate)) return reject(error);
            pending_for(id, *v).chart = std::move(sksl);
            return shader_result(true, "");
        }
        clear_pending(id, false);
        host->set_chart_shader(std::move(sksl));
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "setWidgetShaderUniforms", [&self, reject](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        if (args.numArgs < 2 || args[1] == nullptr) return reject("Uniforms must be an object");
        const auto& spec = *args[1];
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host) return reject(v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        if (!spec.isObject()) return reject("Uniforms must be an object");
        std::vector<canvas::Canvas::NamedUniform> uniforms;
        bool valid = true;
        std::string failure;
        spec.getView().visitObjectMembers([&](std::string_view name, const choc::value::ValueView& value) {
            if (!valid) return;
            if (host->shader_uniform_bound(std::string(name))) {
                valid = false;
                failure = "Uniform '" + std::string(name) + "' is owned by a value binding";
                return;
            }
            canvas::Canvas::NamedUniform u;
            u.name = std::string(name);
            if (value.isArray()) {
                if (value.size() < 1 || value.size() > 4) { valid = false; failure = "Uniform '" + u.name + "' must have 1 to 4 components"; return; }
                u.count = static_cast<int>(value.size());
                for (int i = 0; i < u.count; ++i) u.v[i] = static_cast<float>(value[i].getWithDefault<double>(0.0));
            } else {
                u.count = 1;
                u.v[0] = static_cast<float>(value.getWithDefault<double>(0.0));
            }
            uniforms.push_back(std::move(u));
        });
        if (!valid) return reject(failure);
        // Once a shader is installed, validate the complete batch against
        // its declarations before replacing any previously bound values.
        // Uniform writes made before installation remain deferred and are
        // intentionally accepted for the existing bridge workflow.
        if (!host->custom_shader().empty()) {
            for (const auto& uniform : uniforms) {
                if (reserved_shader_uniform(uniform.name))
                    return reject("Uniform '" + uniform.name + "' is reserved");
                const auto arity = declared_uniform_arity(host->custom_shader(), uniform.name);
                if (!arity)
                    return reject("Shader does not declare uniform '" + uniform.name + "'");
                if (*arity != uniform.count)
                    return reject("Uniform '" + uniform.name + "' expects " +
                                         std::to_string(*arity) + " component(s)");
                for (int i = 0; i < uniform.count; ++i)
                    if (!std::isfinite(uniform.v[i]))
                        return reject("Uniform '" + uniform.name + "' contains a non-finite value");
            }
        }
        auto options = shader_options(*host);
        options.named_uniforms = uniforms;
        for (const auto& binding : host->shader_value_bindings())
            options.named_uniforms.push_back({binding.uniform_name});
        if (auto error = validate_installed_shaders(*v, *host, options); !error.empty())
            return reject(error);
        host->set_shader_uniforms(std::move(uniforms));
        self.request_repaint();
        return shader_result(true, "");
    });

    // bindWidgetShaderUniform(id, uniform, "value:channel")
    // Connects one scalar shader uniform to a live scalar or meter channel.
    // The frame service owns the source lease and applies the existing
    // publish-sequence/staleness rules; this registration only records the
    // declarative edge.
    register_bridge_function(api, "bindWidgetShaderUniform", [&self, reject](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto uniform_name = args.get<std::string>(1, "");
        auto source = args.get<std::string>(2, "");
        const auto fail = [&](BindingOutcome outcome, const std::string& message) {
            self.record_binding_attempt(id, source, BindingTarget::uniform, outcome);
            return reject(message);
        };
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host)
            return fail(v ? BindingOutcome::incompatible_widget : BindingOutcome::null_widget,
                        v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        constexpr std::string_view prefix = "value:";
        if (uniform_name.empty()) return fail(BindingOutcome::empty_param_name, "Uniform name must not be empty");
        if (!host->custom_shader().empty() &&
            !canvas::Canvas::sksl_declares_uniform(host->custom_shader(), uniform_name))
            return fail(BindingOutcome::undeclared_uniform,
                        "Shader does not declare uniform '" + uniform_name + "'");
        const bool is_channel = source.size() > prefix.size() && source.compare(0, prefix.size(), prefix) == 0;
        const std::string channel_name = is_channel ? source.substr(prefix.size()) : std::string{};
        bool found = false;
        self.visit_value_channels([&](ValueChannelSet* channels) {
            if (!is_channel) return;
            if (!channels) return;
            for (const auto& info : channels->infos()) {
                if (info.name != channel_name) continue;
                if (info.shape != ValueChannelShape::scalar &&
                    info.shape != ValueChannelShape::meter) return;
                found = true;
                return;
            }
        });
        if (is_channel && !found)
            return fail(BindingOutcome::unknown_value_channel,
                        "No scalar or meter value channel named '" + channel_name + "'");
        if (!is_channel) {
            state::ParamID param_id = 0;
            if (!self.parameter_id_for_name(source, param_id))
                return fail(BindingOutcome::unknown_param,
                            "No parameter named '" + source + "'");
        }
        const choc::value::Value* transform =
            args.numArgs >= 4 && args[3] != nullptr ? args[3] : nullptr;
        auto options = shader_options(*host);
        options.named_uniforms.push_back({uniform_name});
        if (auto error = validate_installed_shaders(*v, *host, options); !error.empty())
            return reject(error);
        if (!self.add_shader_uniform_binding(id, uniform_name, source, transform))
            return reject("Shader uniform binding was rejected");
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "bindShaderUniform", [&self, reject](choc::javascript::ArgumentList args) {
        const auto id = args.get<std::string>(0, "");
        const auto uniform_name = args.get<std::string>(1, "");
        const auto source = args.get<std::string>(2, "");
        auto* view = self.widget(id);
        auto* host = view ? dynamic_cast<CustomShaderHost*>(view) : nullptr;
        if (!host) return reject(view ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        if (uniform_name.empty()) return reject("Uniform name must not be empty");
        if (!host->custom_shader().empty() &&
            !canvas::Canvas::sksl_declares_uniform(host->custom_shader(), uniform_name)) {
            self.record_binding_attempt(id, source, BindingTarget::uniform,
                                        BindingOutcome::undeclared_uniform);
            return reject("Shader does not declare uniform '" + uniform_name + "'");
        }
        const choc::value::Value* transform =
            args.numArgs >= 4 && args[3] != nullptr ? args[3] : nullptr;
        auto options = shader_options(*host);
        options.named_uniforms.push_back({uniform_name});
        if (auto error = validate_installed_shaders(*view, *host, options); !error.empty())
            return reject(error);
        if (!self.add_shader_uniform_binding(id, uniform_name, source, transform))
            return reject("Shader uniform binding was rejected");
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "clearWidgetShaderUniformBindings", [&self](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host) return shader_result(false, v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        self.clear_shader_uniform_bindings(id);
        host->set_shader_value_bindings({});
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "bindWidgetShaderScope", [&self, reject](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto source = args.get<std::string>(1, "");
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host)
            return reject(v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        constexpr std::string_view prefix = "value:";
        if (source.size() <= prefix.size() || source.compare(0, prefix.size(), prefix) != 0)
            return reject("Shader scope source must be value:<vector-channel>");
        const auto channel_name = source.substr(prefix.size());
        bool found = false;
        float neutral = 0.0f;
        self.visit_value_channels([&](ValueChannelSet* channels) {
            if (!channels) return;
            for (const auto& info : channels->infos()) {
                if (info.name != channel_name) continue;
                if (info.shape != ValueChannelShape::vector) return;
                found = true;
                neutral = info.neutral;
                return;
            }
        });
        if (!found) return reject("No vector value channel named '" + std::string(channel_name) + "'");
        CustomShaderHost::ShaderScopeBinding binding;
        binding.channel_name = std::string(channel_name);
        binding.neutral = neutral;
        binding.data = neutral_scope(binding.channel_name, neutral);
        auto options = shader_options(*host);
        options.data_texture = binding.data;
        auto it = self.pending_scope_shaders_.find(id);
        if (it != self.pending_scope_shaders_.end() &&
            it->second.instance_id == v->import_binding_instance_id()) {
            auto& pending = it->second;
            if (!pending.body.empty()) {
                options.geometry = pending.geometry;
                options.reach = pending.reach;
            }
            const auto& body = pending.body.empty() ? host->custom_shader() : pending.body;
            const auto& chart = pending.chart.empty() ? host->chart_shader() : pending.chart;
            if (!body.empty()) {
                if (auto error = ShaderCanvas::validate_sksl_body(body, options); !error.empty())
                    return reject(error);
            }
            if (!chart.empty()) {
                const auto reach = pending.chart.empty() ? host->chart_reach() : 0.0f;
                if (auto error = validate_chart(*v, chart, reach, options); !error.empty())
                    return reject(error);
            }
            if (!pending.body.empty()) {
                host->set_custom_shader(std::move(pending.body));
                host->set_shader_geometry(std::move(pending.geometry));
                host->set_shader_reach(pending.reach);
            }
            if (!pending.chart.empty())
                host->set_chart_shader(std::move(pending.chart));
            self.pending_scope_shaders_.erase(it);
        } else if (auto error = validate_installed_shaders(*v, *host, options); !error.empty()) {
            return reject(error);
        }
        host->set_shader_scope_binding(std::move(binding));
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "clearWidgetShaderScope", [&self, reject](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host) return reject(v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        auto options = shader_options(*host);
        options.data_texture.reset();
        if (auto error = validate_installed_shaders(*v, *host, options); !error.empty())
            return reject(error);
        host->set_shader_scope_binding(std::nullopt);
        self.request_repaint();
        return shader_result(true, "");
    });

    register_bridge_function(api, "getWidgetShaderUniforms", [&self](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host) return shader_result(false, v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        auto result = choc::value::createObject("");
        for (const auto& u : host->shader_uniforms()) {
            if (u.count == 1) result.addMember(u.name, choc::value::createFloat64(u.v[0]));
            else {
                std::vector<double> values;
                for (int i = 0; i < u.count; ++i) values.push_back(u.v[i]);
                auto array = choc::value::createArray(values);
                result.addMember(u.name, std::move(array));
            }
        }
        auto declared = choc::value::createEmptyArray();
        const std::regex uniform_pattern(R"(\buniform\s+(float[234]?|half[234]?|int|shader)\s+([A-Za-z_][A-Za-z0-9_]*))");
        for (std::sregex_iterator it(host->custom_shader().begin(), host->custom_shader().end(), uniform_pattern),
             end; it != end; ++it) {
            const auto type = (*it)[1].str();
            const auto name = (*it)[2].str();
            auto entry = choc::value::createObject("");
            entry.addMember("name", choc::value::createString(name));
            entry.addMember("type", choc::value::createString(type));
            const int count = type == "float2" || type == "half2" ? 2
                            : type == "float3" || type == "half3" ? 3
                            : type == "float4" || type == "half4" ? 4 : 1;
            entry.addMember("count", count);
            entry.addMember("bound", host->shader_uniform_bound(name));
            entry.addMember("reserved", name == "resolution" || name == "time" ||
                                         name == "value" || name.rfind("pulp_", 0) == 0);
            for (const auto& binding : host->shader_value_bindings()) {
                if (binding.uniform_name == name) {
                    entry.addMember("source", choc::value::createString(
                        binding.channel_name.empty() ? binding.param_name : "value:" + binding.channel_name));
                    break;
                }
            }
            declared.addArrayElement(std::move(entry));
        }
        result.addMember("declared", std::move(declared));
        return result;
    });

    register_bridge_function(api, "setWidgetShaderReach", [&self, reject](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");
        auto reach = static_cast<float>(args.get<double>(1, 0.0));
        auto* v = self.widget(id);
        auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
        if (!host) return reject(v ? "Widget does not support custom shaders" : "No widget with id '" + id + "'");
        if (!std::isfinite(reach) || reach < 0.0f)
            return reject("Shader reach must be finite and non-negative");
        auto options = shader_options(*host);
        options.reach = reach;
        if (auto error = validate_installed_shaders(*v, *host, options); !error.empty())
            return reject(error);
        host->set_shader_reach(reach);
        self.request_repaint();
        return shader_result(true, "");
    });

    // getShaderChartPreset(name, options?) -> {success, error, sksl, reach}
    // Returns a named preset's chart shader source with its options baked in,
    // for inspection, editing, or a later setWidgetShaderChart.
    register_bridge_function(api, "getShaderChartPreset", [](choc::javascript::ArgumentList args) {
        ChartShaderPresetOptions options;
        auto error = args.numArgs > 1 && args[1] != nullptr
                         ? parse_chart_preset_options(*args[1], options)
                         : std::string();
        const auto preset = error.empty()
                                ? make_chart_shader_preset(args.get<std::string>(0, ""), options)
                                : ChartShaderPreset{};
        if (error.empty())
            error = preset.error;
        auto result = shader_result(error.empty(), error);
        result.addMember("sksl", choc::value::createString(preset.sksl));
        result.addMember("reach", choc::value::createFloat64(preset.reach));
        return result;
    });

    // setWidgetShaderChartPreset(id, name, options?) -> {success, error}
    // Installs a named preset as the widget's chart shader, exactly as
    // setWidgetShaderChart would install its source, together with the reach
    // the preset needs (a glow's halo), which pads only the chart draw.
    register_bridge_function(
        api, "setWidgetShaderChartPreset", [&self, reject, clear_pending](choc::javascript::ArgumentList args) {
            auto id = args.get<std::string>(0, "");
            auto* v = self.widget(id);
            auto* host = v ? dynamic_cast<CustomShaderHost*>(v) : nullptr;
            if (!host)
                return reject(v ? "Widget does not support custom shaders"
                                              : "No widget with id '" + id + "'");
            ChartShaderPresetOptions options;
            if (args.numArgs > 2 && args[2] != nullptr) {
                if (auto error = parse_chart_preset_options(*args[2], options); !error.empty())
                    return reject(error);
            }
            auto preset = make_chart_shader_preset(args.get<std::string>(1, ""), options);
            if (!preset.error.empty())
                return reject(preset.error);
            const auto shape = widget_chart_shape(*v);
            if (!shape)
                return reject("Widget '" + id +
                                                "' draws no chart; charts are drawn on knobs and "
                                                "faders");
            auto error = validate_chart(*v, preset.sksl, preset.reach, shader_options(*host));
            if (!error.empty())
                return reject(error);
            clear_pending(id, false);
            host->set_chart_shader(std::move(preset.sksl), preset.reach);
            self.request_repaint();
            return shader_result(true, "");
        });

    // clearWidgetShader(id) -> {success: bool, error: string}
    // Removes the custom shader and restores the default C++ paint path.
    register_bridge_function(api, "clearWidgetShader", [&self](choc::javascript::ArgumentList args) {
        auto id = args.get<std::string>(0, "");

        auto* v = self.widget(id);
        if (!v) return shader_result(false, "No widget with id '" + id + "'");

        auto* host = dynamic_cast<CustomShaderHost*>(v);
        if (!host)
            return shader_result(
                false, "Widget '" + id + "' does not support custom shaders");

        self.pending_scope_shaders_.erase(id);
        host->clear_custom_shader();
        host->set_chart_shader({});
        host->set_shader_geometry(std::nullopt);
        host->set_shader_geometry_spec({}, 0);
        self.request_repaint();
        return shader_result(true, "");
    });

}

void BridgeRegistrars::register_shader_canvas_api(WidgetBridge& self) {
    // `applyShader(canvasId, skslCode)` used to live here. It never compiled or
    // applied anything — it set a `shader.active` theme dimension and returned
    // success for any non-empty string, including un-compilable SkSL and ids
    // that matched no widget. Canvas widgets have no shader path to apply a
    // shader to, so there was nothing for an honest version of it to do.
    //
    // Widget body shaders are reachable through setWidgetShader(); a genuine
    // view-level SkSL post-effect needs a child-shader compositor that does not
    // exist yet, and should arrive with a real consumer rather than as a
    // no-op that reports success.
}

} // namespace vellum::view
