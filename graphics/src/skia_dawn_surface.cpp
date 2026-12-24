#include <vellum/graphics/skia_dawn_surface.hpp>
#include <vellum/graphics/animation.hpp>
#include <vellum/graphics/capture_stats.hpp>
#include <vellum/graphics/damage.hpp>
#include <vellum/graphics/effect.hpp>
#include <vellum/graphics/dawn_bootstrap.hpp>
#include <vellum/graphics/layer_cache.hpp>
#include <vellum/graphics/image_asset.hpp>
#include <vellum/graphics/paint_command.hpp>
#include <vellum/graphics/plot.hpp>
#include <vellum/graphics/render_telemetry.hpp>
#include <vellum/graphics/scene_acceptance.hpp>
#include <vellum/graphics/skia_raster_surface.hpp>
#include <vellum/graphics/vector_asset.hpp>

#include "skia_dawn_surface_test_access.hpp"
#include <gpu_runtime/gpu_diagnostics.hpp>
#include "../../gpu-runtime/src/detail/graphite_pressure.hpp"
#include "../../gpu-runtime/src/detail/log.hpp"
#include <gpu_runtime/gpu_surface.hpp>

#include "animation_testing.hpp"
#include "frame_trace.hpp"
#include "skia_dawn_surface_testing.hpp"
#include "skia_raster_paint.hpp"
#include "skia_resource_caches.hpp"
#include "text_paragraph.hpp"
#include "utf8_text.hpp"


#include "dawn/dawn_proc.h"
#include "dawn/native/DawnNative.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkBlurTypes.h"
#include "include/core/SkColorSpace.h"
#include "include/core/SkData.h"
#include "include/core/SkFontMgr.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkTypeface.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPath.h"
#include "include/core/SkPathBuilder.h"
#include "include/core/SkPathEffect.h"
#include "include/core/SkSamplingOptions.h"
#include "include/core/SkPixmap.h"
#include "include/core/SkRRect.h"
#include "include/core/SkStream.h"
#include "include/core/SkSurface.h"
#include "include/core/SkSurfaceProps.h"
#include "include/core/SkVertices.h"
#include "include/encode/SkPngEncoder.h"
#include "include/effects/SkDashPathEffect.h"
#include "include/effects/SkGradient.h"
#include "include/effects/SkImageFilters.h"
#include "include/core/SkImageFilter.h"
#include "include/core/SkColorFilter.h"
#include "include/effects/SkLumaColorFilter.h"
#include "include/gpu/graphite/BackendTexture.h"
#include "include/gpu/graphite/Context.h"
#include "include/gpu/graphite/ContextOptions.h"
#include "include/gpu/graphite/Image.h"
#include "include/gpu/graphite/Recorder.h"
#include "include/gpu/graphite/Recording.h"
#include "include/gpu/graphite/Surface.h"
#include "include/gpu/graphite/dawn/DawnBackendContext.h"
#include "include/gpu/graphite/dawn/DawnGraphiteTypes.h"
#if defined(__APPLE__)
#include "include/ports/SkFontMgr_mac_ct.h"
#elif defined(_WIN32)
#include "include/ports/SkTypeface_win.h"
#elif defined(__ANDROID__)
#include "include/ports/SkFontMgr_android.h"
#include "include/ports/SkFontScanner_FreeType.h"
#elif defined(__linux__)
#include "include/ports/SkFontMgr_fontconfig.h"
#include "include/ports/SkFontScanner_FreeType.h"
#endif
#include "modules/skparagraph/include/FontCollection.h"
#include "modules/skparagraph/include/Paragraph.h"
#include "modules/skparagraph/include/ParagraphBuilder.h"
#include "modules/skparagraph/include/ParagraphStyle.h"
#include "modules/skparagraph/include/TextStyle.h"
#include "modules/skparagraph/include/TypefaceFontProvider.h"
#include "modules/skunicode/include/SkUnicode_icu.h"
#include "webgpu/webgpu_cpp.h"


#include <algorithm>
#include <functional>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <limits>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

#if SK_MILESTONE >= 160
namespace vellum::detail {

GraphiteBudgetPool& graphite_budget_pool() noexcept {
    static constinit GraphiteBudgetPool pool;
    return pool;
}

} // namespace vellum::detail
#endif

namespace vellum::graphics {
namespace {

std::atomic<std::uint32_t> internal_samples{1U};
std::atomic<bool> rectangle_batching{true};
std::atomic<std::uint64_t> rectangle_batches{0U};
std::atomic<std::uint64_t> rectangle_batch_commands{0U};
std::atomic<bool> enclose_paths{true};
std::atomic<bool> enclose_own_layers{true};
std::atomic<bool> enclose_interpolated_fills{true};
std::atomic<bool> enclose_images{true};
std::atomic<bool> enclose_clips{true};
std::atomic<bool> enclose_group_layers{true};
std::atomic<bool> enclose_vector_assets{true};
std::atomic<bool> enclose_effects{true};
std::atomic<bool> enclose_backdrops{true};

std::atomic<std::uint32_t> failing_recreations{0U};
std::atomic<std::uint32_t> losing_recreations{0U};
std::atomic<std::uint32_t> failing_device_requests{0U};
std::atomic<std::uint32_t> failing_plot_draws{0U};
std::atomic<std::uint32_t> failing_rebuilds{0U};
std::atomic<std::uint32_t> losing_frames{0U};
#if SK_MILESTONE >= 160
std::atomic<std::uint32_t> ooming_submits{0U};
std::atomic<std::uint32_t> ooming_effect_layers{0U};
#endif
std::atomic<std::uint32_t> invalid_submits{0U};
std::mutex uncaptured_errors_mutex;
testing::UncapturedErrors uncaptured_errors;
std::atomic<testing::RecoveryClock> recovery_clock{nullptr};

std::chrono::steady_clock::time_point recovery_now() {
    const auto clock = recovery_clock.load();
    return clock != nullptr ? clock() : std::chrono::steady_clock::now();
}

// The wait before the next attempt after `failures` failures in a row.
std::chrono::steady_clock::duration recovery_backoff(std::uint32_t failures) {
    auto wait = std::chrono::duration_cast<std::chrono::steady_clock::duration>(
        testing::kDeviceRecoveryFirstBackoff);
    const auto cap = std::chrono::duration_cast<std::chrono::steady_clock::duration>(
        testing::kDeviceRecoveryMaxBackoff);
    for (std::uint32_t index = 1; index < failures && wait < cap; ++index) wait *= 2;
    return std::min(wait, cap);
}

// Takes one from a test injection count, reporting whether there was one.
bool take_injection(std::atomic<std::uint32_t>& count) noexcept {
    auto pending = count.load();
    while (pending > 0 && !count.compare_exchange_weak(pending, pending - 1U)) {
    }
    return pending > 0;
}

bool probe_env(const char* name) {
    const char* v = std::getenv(name);
    return v != nullptr && *v == '1';
}
#define PROBE(...) do { if (probe_env("VELLUM_PROBE")) { std::fprintf(stderr, "PROBE " __VA_ARGS__); std::fputc('\n', stderr); std::fflush(stderr); } } while (0)

// Dawn rejects a whole command buffer for one invalid command, so an error
// nobody reports is a frame that reads back empty with no cause given.
void report_uncaptured_error(wgpu::ErrorType type, wgpu::StringView message) noexcept {
    const std::string_view text =
        message.data == nullptr ? std::string_view{} : std::string_view(message.data, message.length);
    gpu_runtime::detail::log_error("Vellum graphics: WebGPU error ({}): {}",
                                   static_cast<int>(type), text);
    gpu_runtime::emit_gpu_diagnostic(gpu_runtime::GpuDiagnosticSeverity::error,
                                     "dawn.uncaptured_error", text);
    try {
        const std::lock_guard lock(uncaptured_errors_mutex);
        ++uncaptured_errors.count;
        uncaptured_errors.last = text;
    } catch (...) {
    }
}

void set_error(std::string* destination, std::string message) {
    if (destination != nullptr) {
        *destination = std::move(message);
    }
}

std::string backend_name(wgpu::BackendType backend) {
    switch (backend) {
        case wgpu::BackendType::Metal: return "Metal";
        case wgpu::BackendType::D3D12: return "D3D12";
        case wgpu::BackendType::Vulkan: return "Vulkan";
        case wgpu::BackendType::OpenGL: return "OpenGL";
        case wgpu::BackendType::OpenGLES: return "OpenGLES";
        case wgpu::BackendType::Null: return "Null";
        case wgpu::BackendType::WebGPU: return "WebGPU";
        default: return "Unknown";
    }
}

wgpu::BackendType platform_backend() {
#if defined(__APPLE__)
    return wgpu::BackendType::Metal;
#elif defined(_WIN32)
    return wgpu::BackendType::D3D12;
#else
    return wgpu::BackendType::Vulkan;
#endif
}

const char* platform_backend_name() {
#if defined(__APPLE__)
    return "Metal";
#elif defined(_WIN32)
    return "D3D12";
#else
    return "Vulkan";
#endif
}

std::string string_view(wgpu::StringView value) {
    if (value.data == nullptr || value.length == 0) {
        return {};
    }
    return {value.data, value.length};
}

SkBlendMode sk_blend_mode(BlendMode mode) {
    switch (mode) {
        case BlendMode::normal:
        case BlendMode::source_over: return SkBlendMode::kSrcOver;
        case BlendMode::multiply: return SkBlendMode::kMultiply;
        case BlendMode::screen: return SkBlendMode::kScreen;
        case BlendMode::overlay: return SkBlendMode::kOverlay;
        case BlendMode::darken: return SkBlendMode::kDarken;
        case BlendMode::lighten: return SkBlendMode::kLighten;
        case BlendMode::difference: return SkBlendMode::kDifference;
        case BlendMode::exclusion: return SkBlendMode::kExclusion;
        case BlendMode::destination_in: return SkBlendMode::kDstIn;
        case BlendMode::destination_out: return SkBlendMode::kDstOut;
        case BlendMode::hue: return SkBlendMode::kHue;
        case BlendMode::saturation: return SkBlendMode::kSaturation;
        case BlendMode::color: return SkBlendMode::kColor;
        case BlendMode::luminosity: return SkBlendMode::kLuminosity;
        case BlendMode::color_dodge: return SkBlendMode::kColorDodge;
        case BlendMode::color_burn: return SkBlendMode::kColorBurn;
        case BlendMode::hard_light: return SkBlendMode::kHardLight;
        case BlendMode::soft_light: return SkBlendMode::kSoftLight;
        case BlendMode::clear: return SkBlendMode::kClear;
        case BlendMode::source: return SkBlendMode::kSrc;
        case BlendMode::destination: return SkBlendMode::kDst;
        case BlendMode::source_in: return SkBlendMode::kSrcIn;
        case BlendMode::source_out: return SkBlendMode::kSrcOut;
        case BlendMode::source_atop: return SkBlendMode::kSrcATop;
        case BlendMode::destination_over: return SkBlendMode::kDstOver;
        case BlendMode::destination_atop: return SkBlendMode::kDstATop;
        case BlendMode::exclusive_or: return SkBlendMode::kXor;
        case BlendMode::plus: return SkBlendMode::kPlus;
    }
    return SkBlendMode::kSrcOver;
}

SkColor4f sk_color(Color color) {
    return {color.red, color.green, color.blue, color.alpha};
}

SkColor4f sk_color(Color color, float opacity) {
    return {color.red, color.green, color.blue, color.alpha * opacity};
}

SkMatrix sk_matrix(const Affine2D& transform) {
    return SkMatrix::MakeAll(
        transform.a, transform.c, transform.tx,
        transform.b, transform.d, transform.ty,
        0.0F, 0.0F, 1.0F);
}

SkRRect rounded_rect(const SkRect& rect, const CornerRadii& radii, float outset = 0.0F) {
    const auto grown = [outset](float radius) {
        const float value = std::max(0.0F, radius + outset);
        return SkVector{value, value};
    };
    const SkVector corners[4]{
        grown(radii.top_left),
        grown(radii.top_right),
        grown(radii.bottom_right),
        grown(radii.bottom_left),
    };
    SkRRect result;
    result.setRectRadii(rect, corners);
    return result;
}

// Textures uploaded for one frame, so a texture shared by several meshes (a
// glyph atlas, say) is hashed and looked up once.
struct MeshTextureCache final {
    skgpu::graphite::Recorder* recorder = nullptr;
    std::unordered_map<const MeshTexture*, sk_sp<SkImage>> images;
    /// The same for image assets, which the scene keeps alive for the frame.
    std::unordered_map<const ImageAsset*, sk_sp<SkImage>> assets;
};

// What one frame draws with: the per-frame texture map, the surface's
// cross-frame caches, and the count of offscreen layers the frame opens.
struct FrameResources final {
    MeshTextureCache meshes;
    detail::SkiaResourceCaches* caches = nullptr;
    std::size_t layers = 0;
    /// Device pixels per logical pixel, which plots lay their columns out in.
    float scale = 1.0F;
    /// Textures this frame cached. Their uploads exist only in this frame's
    /// recording, so a frame that fails before it is submitted drops them.
    std::vector<detail::TextureKey> uploaded;
    /// Offscreen effect layers recorded this frame, kept alive until the
    /// frame's recording is snapped so a layer drawn into another layer keeps
    /// its pending work.
    std::vector<sk_sp<SkSurface>> effect_layers;
};

sk_sp<SkShader> linear_gradient_shader(
    const ResolvedLinearGradient& gradient, float opacity, FrameResources& resources,
    std::string* error) {
    if (gradient.stops.size() < 2U) {
        set_error(error, "Vellum linear gradient needs at least two stops");
        return nullptr;
    }
    const float vector_x = gradient.end_x - gradient.start_x;
    const float vector_y = gradient.end_y - gradient.start_y;
    const float length = std::hypot(vector_x, vector_y);
    if (length <= 0.0F) {
        set_error(error, "Vellum linear gradient has a zero-length paint box");
        return nullptr;
    }
    const float direction_x = vector_x / length;
    const float direction_y = vector_y / length;
    const bool repeats = gradient.repeating || gradient.spread != GradientSpread::pad;
    const float cycle = repeats && gradient.repeat_length > 0.0F ? gradient.repeat_length : length;
    const SkPoint points[]{
        {gradient.start_x, gradient.start_y},
        {gradient.start_x + direction_x * cycle,
         gradient.start_y + direction_y * cycle},
    };
    const bool linear = gradient.kind == GradientKind::linear;
    detail::GradientKey key{
        .points = {linear ? points[0].fX : 0.0F, linear ? points[0].fY : 0.0F,
                   linear ? points[1].fX : 0.0F, linear ? points[1].fY : 0.0F},
        .kind = gradient.kind,
        .spread = gradient.spread,
        .interpolation = gradient.interpolation,
        .color_space = gradient.color_space,
        .repeat_length = gradient.repeat_length,
        .geometry = {gradient.center_x, gradient.center_y, gradient.radius_x,
                     gradient.radius_y, gradient.focal_x, gradient.focal_y,
                     gradient.start_radius, gradient.end_radius},
        .angle_degrees = gradient.angle_degrees,
        .end_angle_degrees = gradient.end_angle_degrees,
        .repeating = repeats,
    };
    key.colors.reserve(gradient.stops.size());
    key.positions.reserve(gradient.stops.size());
    for (const auto& stop : gradient.stops) {
        const auto color = sk_color(stop.color, opacity);
        key.colors.push_back({color.fR, color.fG, color.fB, color.fA});
        key.positions.push_back(stop.position);
    }
    sk_sp<SkShader> shader;
    auto* caches = resources.caches;
    if (const auto* cached = caches != nullptr ? caches->gradients.find(key, caches->frame)
                                               : nullptr) {
        shader = *cached;
    } else {
        std::vector<SkColor4f> colors;
        colors.reserve(key.colors.size());
        for (const auto& color : key.colors) {
            colors.push_back({color.red, color.green, color.blue, color.alpha});
        }
        const auto tile_mode = gradient.spread == GradientSpread::reflect ? SkTileMode::kMirror
                               : repeats                                   ? SkTileMode::kRepeat
                                                                           : SkTileMode::kClamp;
        const bool legacy = gradient.interpolation == GradientInterpolation::srgb &&
                            (gradient.color_space.empty() || gradient.color_space == "srgb");
        SkGradient::Interpolation interpolation;
        sk_sp<SkColorSpace> source_color_space;
        if (!legacy) {
            interpolation.fInPremul = SkGradient::Interpolation::InPremul::kYes;
            switch (gradient.interpolation) {
            case GradientInterpolation::srgb:
                interpolation.fColorSpace = SkGradient::Interpolation::ColorSpace::kSRGB;
                break;
            case GradientInterpolation::linear_srgb:
                interpolation.fColorSpace = SkGradient::Interpolation::ColorSpace::kSRGBLinear;
                break;
            case GradientInterpolation::oklab:
                interpolation.fColorSpace = SkGradient::Interpolation::ColorSpace::kOKLab;
                break;
            }
            if (gradient.color_space.empty() || gradient.color_space == "srgb") {
                source_color_space = SkColorSpace::MakeSRGB();
            } else if (gradient.color_space == "linear-srgb") {
                source_color_space = SkColorSpace::MakeSRGBLinear();
            } else if (gradient.color_space == "display-p3") {
                source_color_space =
                    SkColorSpace::MakeRGB(SkNamedTransferFn::kSRGB, SkNamedGamut::kDisplayP3);
            } else {
                set_error(error,
                          "Vellum gradient colour space is unsupported: " + gradient.color_space);
                return nullptr;
            }
            if (!source_color_space) {
                set_error(error, "Vellum could not create gradient colour space: " +
                                     gradient.color_space);
                return nullptr;
            }
        }
        const SkGradient shader_gradient{
            SkGradient::Colors(colors, key.positions, tile_mode, std::move(source_color_space)),
            interpolation,
        };
        if (gradient.kind == GradientKind::radial) {
            const float rx = std::max(gradient.radius_x, 1.0e-6F);
            const float ry = std::max(gradient.radius_y, 1.0e-6F);
            const SkMatrix local = SkMatrix::MakeAll(
                rx, 0.0F, gradient.center_x,
                0.0F, ry, gradient.center_y,
                0.0F, 0.0F, 1.0F);
            shader = SkShaders::RadialGradient({0.0F, 0.0F}, 1.0F,
                                                shader_gradient, &local);
        } else if (gradient.kind == GradientKind::two_circle_radial) {
            shader = SkShaders::TwoPointConicalGradient(
                {gradient.focal_x, gradient.focal_y}, gradient.start_radius,
                {gradient.center_x, gradient.center_y}, gradient.end_radius, shader_gradient);
        } else if (gradient.kind == GradientKind::conic) {
            const SkMatrix local = SkMatrix::RotateDeg(gradient.angle_degrees - 90.0F,
                                                       {gradient.center_x, gradient.center_y});
            shader = SkShaders::SweepGradient({gradient.center_x, gradient.center_y}, 0.0F,
                                              360.0F, shader_gradient, &local);
        } else {
            shader = SkShaders::LinearGradient(points, shader_gradient);
        }
        if (!shader) {
            set_error(error, "Vellum could not create the linear-gradient shader");
            return nullptr;
        }
        if (caches != nullptr) {
            const auto bytes = detail::gradient_bytes(key);
            caches->gradients.insert(std::move(key), shader, bytes, caches->frame);
        }
    }
    return shader;
}

bool draw_linear_gradient(
    SkCanvas& canvas, const PaintCommand& command,
    const ResolvedLinearGradient& gradient, float opacity, FrameResources& resources,
    std::string* error) {
    if (command.bounds.width <= 0.0F || command.bounds.height <= 0.0F) return true;
    auto shader = linear_gradient_shader(gradient, opacity, resources, error);
    if (!shader) return false;

    canvas.save();
    const auto rect = SkRect::MakeXYWH(
        command.bounds.x, command.bounds.y,
        command.bounds.width, command.bounds.height);
    if (is_rounded(command.corner_radii)) {
        canvas.clipRRect(rounded_rect(rect, command.corner_radii), true);
    } else {
        canvas.clipRect(rect, true);
    }
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setShader(std::move(shader));
    canvas.drawRect(rect, paint);
    canvas.restore();
    return true;
}

std::string code_point_name(std::uint32_t code_point) {
    std::array<char, 16> buffer{};
    std::snprintf(buffer.data(), buffer.size(), "U+%04X", code_point);
    return buffer.data();
}

// One `kTextGlyphMissingCode` warning for each text node of `scene` with
// characters it cannot draw, in depth-first order.
std::vector<LoweringDiagnostic> missing_glyph_diagnostics(const Scene& scene,
                                                          std::string_view directory) {
    std::vector<const SceneNode*> nodes;
    std::vector<std::size_t> first_query;
    std::vector<detail::GlyphQuery> queries;
    const std::function<void(const SceneNode&)> walk = [&](const SceneNode& node) {
        if (node.kind == SceneNode::Kind::text) {
            nodes.push_back(&node);
            first_query.push_back(queries.size());
            if (node.text_runs.empty()) queries.push_back({node.font_family, node.text});
            for (const auto& run : node.text_runs) {
                queries.push_back({run.style.font_family, run.text});
            }
        }
        for (const auto& child : node.children) walk(child);
    };
    walk(scene.root);
    std::vector<LoweringDiagnostic> output;
    if (queries.empty()) return output;
    const bool box = draws_missing_glyph_box(scene.scene_version);
    const auto found = detail::find_missing_glyphs(
        directory, queries,
        box ? detail::MissingGlyphs::notdef_box : detail::MissingGlyphs::question_mark);
    if (found.size() != queries.size()) return output;
    for (std::size_t index = 0; index < nodes.size(); ++index) {
        const auto end = index + 1U < nodes.size() ? first_query[index + 1U] : queries.size();
        std::vector<std::uint32_t> missing;
        for (auto query = first_query[index]; query < end; ++query) {
            missing.insert(missing.end(), found[query].begin(), found[query].end());
        }
        std::sort(missing.begin(), missing.end());
        missing.erase(std::unique(missing.begin(), missing.end()), missing.end());
        if (missing.empty()) continue;
        std::string names;
        for (const auto code_point : missing) {
            if (!names.empty()) names += ", ";
            names += code_point_name(code_point);
        }
        const auto& node = *nodes[index];
        output.push_back({
            .severity = LoweringDiagnostic::Severity::warning,
            .disposition = LoweringDiagnostic::Disposition::unsupported,
            .code = std::string(kTextGlyphMissingCode),
            .node_id = node.id,
            .property = "text",
            .message = "text " + node.id + " has no packaged glyph for " + names +
                       (box ? "; drawn as the missing-glyph box" : "; drawn as ?"),
        });
    }
    return output;
}

detail::ParagraphAlign paragraph_align(TextAlign align) {
    switch (align) {
    case TextAlign::start: return detail::ParagraphAlign::start;
    case TextAlign::center: return detail::ParagraphAlign::center;
    case TextAlign::end: return detail::ParagraphAlign::end;
    case TextAlign::justify: return detail::ParagraphAlign::justify;
    }
    return detail::ParagraphAlign::start;
}

// Shapes the paragraph `key` describes through `detail::shape_paragraph`.
// Without a layout it is one unwrapped, left-aligned line, as every scene
// before version 13 drew it; with one it wraps at `key.width`.
bool build_text_paragraph(
    const detail::ParagraphKey& key,
    detail::CachedParagraph& built,
    std::string* error) {
    detail::ParagraphRequest request{
        .font_directory = key.font_directory,
        .missing_glyphs = key.missing_glyph_box ? detail::MissingGlyphs::notdef_box
                                                : detail::MissingGlyphs::question_mark,
    };
    request.runs.reserve(key.runs.size());
    for (const auto& run : key.runs) {
        request.runs.push_back({
            .text = run.text,
            .style = {.font_family = run.style.font_family,
                      .font_weight = run.style.font_weight,
                      .font_size = run.style.font_size,
                      .letter_spacing = run.style.letter_spacing,
                      .color = sk_color(run.style.color),
                      .underline = run.style.underline,
                      .strikethrough = run.style.strikethrough,
                      .italic = run.style.italic},
        });
    }
    if (key.layout) {
        request.wrap = detail::ParagraphWrap{
            .width = key.width,
            .align = paragraph_align(key.layout->align),
            .line_height = key.layout->line_height,
            .max_lines = key.layout->max_lines,
            .ellipsis = key.layout->ellipsis,
        };
    }
    detail::ShapedParagraph shaped;
    if (!detail::shape_paragraph(request, shaped, error)) return false;
    built.paragraph = std::move(shaped.paragraph);
    built.metrics = {
        .width = shaped.width,
        .ascent = shaped.ascent,
        .descent = shaped.descent,
        .baseline = shaped.baseline,
    };
    built.line_count = shaped.lines;
    built.unresolved = std::move(shaped.unresolved);
    return true;
}

bool draw_rectangle(SkCanvas& canvas, const PaintCommand& command, float opacity,
                    FrameResources& resources, std::string* error) {
    const auto rect = SkRect::MakeXYWH(
        command.bounds.x, command.bounds.y,
        command.bounds.width, command.bounds.height);
    for (const auto& shadow : command.box_shadows) {
        if (shadow.inset) continue;
        SkPaint shadow_paint;
        shadow_paint.setAntiAlias(true);
        shadow_paint.setColor4f(sk_color(shadow.color, opacity));
        if (shadow.blur_radius > 0.0F) {
            shadow_paint.setMaskFilter(SkMaskFilter::MakeBlur(
                kNormal_SkBlurStyle, shadow.blur_radius * 0.5F, true));
        }
        const auto shadow_rect = SkRect::MakeXYWH(
            command.bounds.x + shadow.offset_x - shadow.spread_radius,
            command.bounds.y + shadow.offset_y - shadow.spread_radius,
            command.bounds.width + shadow.spread_radius * 2.0F,
            command.bounds.height + shadow.spread_radius * 2.0F);
        canvas.save();
        if (is_rounded(command.corner_radii)) {
            canvas.clipRRect(
                rounded_rect(rect, command.corner_radii), SkClipOp::kDifference, true);
        } else {
            canvas.clipRect(rect, SkClipOp::kDifference, true);
        }
        canvas.drawRRect(
            rounded_rect(shadow_rect, command.corner_radii, shadow.spread_radius),
            shadow_paint);
        canvas.restore();
    }

    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setColor4f(sk_color(command.fill, opacity));
    if (is_rounded(command.corner_radii)) {
        canvas.drawRRect(rounded_rect(rect, command.corner_radii), paint);
    } else {
        canvas.drawRect(rect, paint);
    }
    for (const auto& declared : command.fill_gradients) {
        const auto gradient = resolve_linear_gradient(command.bounds, declared);
        if (!draw_linear_gradient(canvas, command, gradient, opacity, resources, error)) {
            return false;
        }
    }
    for (const auto& shadow : command.box_shadows) {
        if (!shadow.inset || shadow.color.alpha <= 0.0F) continue;
        SkPaint shadow_paint;
        shadow_paint.setAntiAlias(true);
        shadow_paint.setColor4f(sk_color(shadow.color, opacity));
        auto hole = rect.makeInset(shadow.spread_radius, shadow.spread_radius);
        hole.offset(shadow.offset_x, shadow.offset_y);
        canvas.save();
        canvas.clipRRect(rounded_rect(rect, command.corner_radii), SkClipOp::kIntersect, true);
        if (hole.isEmpty()) {
            canvas.drawRect(rect, shadow_paint);
        } else {
            if (shadow.blur_radius > 0.0F) {
                shadow_paint.setMaskFilter(SkMaskFilter::MakeBlur(
                    kNormal_SkBlurStyle, shadow.blur_radius * 0.5F, true));
            }
            // Blur the outside of the shifted hole through the clipped box.
            // Keep the outer edge of the mask beyond the blur's reach.
            auto mask = rect;
            mask.join(hole);
            const float padding = 1.5F * shadow.blur_radius + 2.0F;
            mask.outset(padding, padding);
            canvas.drawDRRect(SkRRect::MakeRect(mask),
                rounded_rect(hole, command.corner_radii, -shadow.spread_radius), shadow_paint);
        }
        canvas.restore();
    }
    if (command.border_width > 0.0F && command.border_color.alpha > 0.0F) {
        // A CSS border lies inside the box, so the stroke is centred half a
        // width in from each edge and cannot exceed the box.
        const float width = std::min(command.border_width,
                                     std::min(rect.width(), rect.height()) * 0.5F);
        const float inset = width * 0.5F;
        const auto inner = rect.makeInset(inset, inset);
        SkPaint border;
        border.setAntiAlias(true);
        border.setStyle(SkPaint::kStroke_Style);
        border.setStrokeWidth(width);
        border.setColor4f(sk_color(command.border_color, opacity));
        if (is_rounded(command.corner_radii)) {
            canvas.drawRRect(rounded_rect(inner, command.corner_radii, -inset), border);
        } else {
            canvas.drawRect(inner, border);
        }
    }
    return true;
}

// Triangle edges have no coverage antialiasing. Only device-aligned opaque
// boxes can share a draw without changing the rectangle path's edge pixels.
bool batchable_rectangle(const PaintCommand& command, float scale) {
    if (command.kind != PaintCommand::Kind::rectangle ||
        !is_identity(command.transform) || command.opacity != 1.0F ||
        command.fill.alpha != 1.0F || !command.fill_gradients.empty() ||
        !command.box_shadows.empty() || is_rounded(command.corner_radii) ||
        command.border_width > 0.0F ||
        command.corner_radius != 0.0F || command.bounds.width <= 0.0F ||
        command.bounds.height <= 0.0F) {
        return false;
    }
    const auto rect = SkRect::MakeXYWH(command.bounds.x, command.bounds.y,
                                     command.bounds.width, command.bounds.height);
    for (const float edge : {rect.left(), rect.top(), rect.right(), rect.bottom()}) {
        const float pixel = edge * scale;
        // Keep triangle arithmetic in a conservative, exactly representable
        // device-coordinate range as well as excluding nonfinite bounds.
        if (!std::isfinite(pixel) || std::abs(pixel) > 1048576.0F ||
            std::floor(pixel) != pixel) {
            return false;
        }
    }
    return true;
}

constexpr std::size_t kRectangleBatchLimit = 256U;

bool draw_rectangle_batch(SkCanvas& canvas, const std::vector<PaintCommand>& commands,
                          std::size_t begin, std::size_t end) {
    std::array<SkPoint, kRectangleBatchLimit * 6U> positions;
    std::size_t count = 0;
    for (auto index = begin; index < end; ++index) {
        const auto& box = commands[index].bounds;
        const float right = box.x + box.width;
        const float bottom = box.y + box.height;
        positions[count++] = {box.x, box.y};
        positions[count++] = {right, box.y};
        positions[count++] = {right, bottom};
        positions[count++] = {box.x, box.y};
        positions[count++] = {right, bottom};
        positions[count++] = {box.x, bottom};
    }
    const auto vertices = SkVertices::MakeCopy(SkVertices::kTriangles_VertexMode,
                                               static_cast<int>(count), positions.data(),
                                               nullptr, nullptr);
    if (!vertices) return false;
    SkPaint paint;
    paint.setColor4f(sk_color(commands[begin].fill));
    // No vertex colours or shader: the paint supplies the shared solid fill.
    canvas.drawVertices(vertices, SkBlendMode::kModulate, paint);
    ++rectangle_batches;
    rectangle_batch_commands += end - begin;
    return true;
}

SkRect layer_rect(const Rect& rect) {
    return SkRect::MakeXYWH(rect.x, rect.y, rect.width, rect.height).makeOutset(1.0F, 1.0F);
}

using ParagraphSlot = detail::CachedParagraph;

// What `command` shapes `runs` with: its layout, the box width it wraps at
// and how it draws missing glyphs.
detail::ParagraphKey paragraph_key(const PaintCommand& command, std::vector<TextRun> runs,
                                   std::string_view directory) {
    return {
        .font_directory = std::string(directory),
        .runs = std::move(runs),
        .layout = command.text_layout,
        .width = command.text_layout ? command.bounds.width : 0.0F,
        .missing_glyph_box = command.missing_glyph_box,
    };
}

// Finds the laid-out paragraph for `command` drawn with `runs`, or builds and
// caches it.
bool paragraph_for(const PaintCommand& command, std::vector<TextRun> runs,
                   std::string_view directory, FrameResources& resources, ParagraphSlot& slot,
                   std::string* error) {
    auto* caches = resources.caches;
    auto key = paragraph_key(command, std::move(runs), directory);
    if (caches != nullptr) {
        if (const auto* cached = caches->paragraphs.find(key, caches->frame)) {
            slot = *cached;
            return true;
        }
    }
    if (!build_text_paragraph(key, slot, error)) return false;
    if (caches != nullptr) {
        const auto bytes = detail::estimated_paragraph_bytes(key);
        caches->paragraphs.insert(std::move(key), slot, bytes, caches->frame);
    }
    return true;
}

std::vector<TextRun> runs_of(const PaintCommand& command) {
    if (!command.text_runs.empty() || command.text.empty()) return command.text_runs;
    return {{
        .text = command.text,
        .style = {
            .font_family = command.font_family,
            .font_weight = command.font_weight,
            .font_size = command.font_size,
            .letter_spacing = command.letter_spacing,
            .color = command.fill,
            .underline = command.underline,
            .strikethrough = command.strikethrough,
            .italic = command.italic,
        },
    }};
}

// The runs `draw_text` shapes, with `opacity` folded into their colours.
std::vector<TextRun> text_draw_runs(const PaintCommand& command, float opacity) {
    auto runs = runs_of(command);
    for (auto& run : runs) run.style.color.alpha *= opacity;
    return runs;
}

bool draw_text(SkCanvas& canvas, const PaintCommand& command, float opacity,
               float layer_opacity, std::string_view directory, FrameResources& resources,
               ParagraphSlot* slot, std::string* error) {
    ParagraphSlot built;
    ParagraphSlot& cached = slot != nullptr ? *slot : built;
    if (!cached.paragraph &&
        !paragraph_for(command, text_draw_runs(command, opacity), directory, resources, cached,
                       error)) {
        return false;
    }
    auto& paragraph = cached.paragraph;
    const auto& metrics = cached.metrics;
    if (layer_opacity < 1.0F) {
        const float overhang = command.font_size;
        const auto extent = SkRect::MakeXYWH(
            command.bounds.x - overhang, command.bounds.y - overhang,
            std::max(command.bounds.width, metrics.width) + overhang * 2.0F,
            std::max(command.bounds.height, metrics.ascent + metrics.descent) +
                overhang * 2.0F);
        canvas.saveLayerAlphaf(&extent, layer_opacity);
        ++resources.layers;
    }
    paragraph->paint(&canvas, command.bounds.x, command.bounds.y);
    if (layer_opacity < 1.0F) canvas.restore();
    return true;
}

// Uploads premultiplied RGBA8 texels, or reuses the cross-frame upload of the
// same size and texel digest. `digest` is called only when the texture cache
// is on. `what` names the texture in errors.
sk_sp<SkImage> upload_texels(
    std::uint32_t width, std::uint32_t height, std::span<const std::uint8_t> texels,
    const std::function<detail::TextureDigest()>& digest, FrameResources& resources,
    const char* what, std::string* error) {
    // Across frames a texture is found by its content, never its address: a
    // producer may reuse an allocation for different texels.
    auto* caches = resources.caches;
    detail::TextureKey key{.width = width, .height = height};
    if (caches != nullptr && !caches->textures.enabled()) caches = nullptr;
    if (caches != nullptr) {
        key.digest = digest();
        if (const auto* cached = caches->textures.find(key, caches->frame)) return *cached;
    }
    const auto info = SkImageInfo::Make(
        static_cast<int>(width), static_cast<int>(height),
        kRGBA_8888_SkColorType, kPremul_SkAlphaType);
    auto raster = SkImages::RasterFromData(
        info, SkData::MakeWithCopy(texels.data(), texels.size()),
        static_cast<std::size_t>(width) * 4U);
    if (!raster) {
        set_error(error, std::string("Skia could not wrap ") + what);
        return nullptr;
    }
    auto* recorder = resources.meshes.recorder;
    if (recorder == nullptr) return raster;
    auto uploaded = SkImages::TextureFromImage(recorder, raster.get(), {});
    if (!uploaded) {
        set_error(error, std::string("Skia Graphite could not upload ") + what);
        return nullptr;
    }
    if (caches != nullptr &&
        caches->textures.insert(key, uploaded, texels.size(), caches->frame)) {
        resources.uploaded.push_back(key);
    }
    return uploaded;
}

sk_sp<SkImage> mesh_texture_image(
    const MeshTexture& texture, FrameResources& resources, std::string* error) {
    auto& cache = resources.meshes;
    if (const auto found = cache.images.find(&texture); found != cache.images.end()) {
        return found->second;
    }
    auto image = upload_texels(
        texture.width, texture.height, texture.premultiplied_rgba,
        [&texture] { return detail::sha256(texture.premultiplied_rgba); }, resources,
        "a mesh texture", error);
    if (image) cache.images.emplace(&texture, image);
    return image;
}

// An image asset's texture. Its texel digest is remembered under the content
// hash while the hash still names this asset (see `detail::ImageDigest`).
sk_sp<SkImage> image_asset_texture(
    const std::shared_ptr<const ImageAsset>& asset, FrameResources& resources,
    std::string* error) {
    auto& cache = resources.meshes;
    if (const auto found = cache.assets.find(asset.get()); found != cache.assets.end()) {
        return found->second;
    }
    const auto digest = [&asset, &resources] {
        auto* caches = resources.caches;
        if (auto* known = caches->image_digests.find(asset->content_hash, caches->frame);
            known != nullptr && known->asset.lock() == asset) {
            return known->digest;
        }
        const auto computed = detail::sha256(asset->premultiplied_rgba);
        caches->image_digests.insert(asset->content_hash, {asset, computed},
                                     detail::kImageDigestBytes, caches->frame);
        return computed;
    };
    auto image = upload_texels(asset->width, asset->height, asset->premultiplied_rgba, digest,
                               resources, "an image asset", error);
    if (image) cache.assets.emplace(asset.get(), image);
    return image;
}

// Vertex colours arrive premultiplied; SkVertices takes straight-alpha SkColor.
SkColor straight_vertex_color(std::uint32_t premultiplied_rgba) {
    const auto channel = [premultiplied_rgba](int shift) {
        return (premultiplied_rgba >> shift) & 0xFFU;
    };
    const std::uint32_t alpha = channel(0);
    const auto unpremultiply = [alpha](std::uint32_t value) {
        if (alpha == 0U) return 0U;
        return std::min(255U, (value * 255U + alpha / 2U) / alpha);
    };
    return SkColorSetARGB(alpha, unpremultiply(channel(24)),
                          unpremultiply(channel(16)), unpremultiply(channel(8)));
}

bool draw_mesh(SkCanvas& canvas, const PaintCommand& command,
               FrameResources& resources, std::string* error) {
    if (!command.mesh) return true;
    const auto& mesh = *command.mesh;
    std::string reason;
    if (!mesh_is_valid(mesh, &reason)) {
        set_error(error, "mesh " + command.node_id + " cannot be drawn: " + reason);
        return false;
    }
    if (mesh.indices.empty()) return true;
    if (mesh.indices.size() > static_cast<std::size_t>(std::numeric_limits<int>::max())) {
        set_error(error, "mesh " + command.node_id + " has too many indices");
        return false;
    }

    sk_sp<SkImage> image;
    if (mesh.texture) {
        image = mesh_texture_image(*mesh.texture, resources, error);
        if (!image) return false;
    }
    // Expand the indexed list: SkVertices indices are 16-bit, and a mesh may
    // name more vertices than that.
    const auto count = mesh.indices.size();
    std::vector<SkPoint> positions(count);
    std::vector<SkColor> colors(count);
    std::vector<SkPoint> texture_coordinates(image ? count : 0U);
    for (std::size_t index = 0; index < count; ++index) {
        const auto& vertex = mesh.vertices[mesh.indices[index]];
        positions[index] = {command.bounds.x + vertex.x, command.bounds.y + vertex.y};
        colors[index] = straight_vertex_color(vertex.premultiplied_rgba);
        if (image) {
            texture_coordinates[index] = {
                vertex.u * static_cast<float>(mesh.texture->width),
                vertex.v * static_cast<float>(mesh.texture->height)};
        }
    }
    const auto vertices = SkVertices::MakeCopy(
        SkVertices::kTriangles_VertexMode, static_cast<int>(count), positions.data(),
        image ? texture_coordinates.data() : nullptr, colors.data());
    if (!vertices) {
        set_error(error, "Skia could not build the vertices of mesh " + command.node_id);
        return false;
    }

    SkPaint paint;
    paint.setAntiAlias(false);
    // drawVertices combines the paint's colour (or shader) with the vertex
    // colours through the blend mode, and the default paint colour is opaque
    // black. White under kModulate leaves the vertex colours as they are.
    paint.setColor(SK_ColorWHITE);
    if (image) {
        // Texture coordinates are in texel units, so a coordinate inside a
        // texel samples that texel.
        paint.setShader(image->makeShader(
            SkTileMode::kClamp, SkTileMode::kClamp,
            SkSamplingOptions(SkFilterMode::kNearest)));
    }
    canvas.save();
    if (mesh.clip_enabled) {
        canvas.clipRect(
            SkRect::MakeXYWH(command.bounds.x + mesh.clip.x, command.bounds.y + mesh.clip.y,
                             std::max(0.0F, mesh.clip.width),
                             std::max(0.0F, mesh.clip.height)),
            false);
    }
    // With a texture, the shader's texel is multiplied by the vertex colour.
    canvas.drawVertices(vertices, SkBlendMode::kModulate, paint);
    canvas.restore();
    return true;
}

// A plot is device-pixel-aligned rectangles drawn without anti-aliasing, so
// it reproduces exactly through any damage clip.
bool draw_plot(SkCanvas& canvas, const PaintCommand& command, float opacity,
               const FrameResources& resources, std::string* error) {
    if (!command.plot) return true;
    std::string reason;
    if (!plot_is_valid(*command.plot, &reason)) {
        set_error(error, "plot " + command.node_id + " cannot be drawn: " + reason);
        return false;
    }
    if (take_injection(failing_plot_draws)) {
        set_error(error, "test injection: plot draw failed");
        return false;
    }
    const auto& plot = *command.plot;
    const auto geometry = plot_geometry(plot, command.fill, command.bounds, resources.scale);
    SkPaint paint;
    paint.setAntiAlias(false);
    for (const auto& piece : geometry.rects) {
        Color color = command.fill;
        if (piece.layer == PlotLayer::fill) color = plot.fill_color;
        if (piece.layer == PlotLayer::line) color = plot.line_color;
        if (piece.layer == PlotLayer::peak) color = plot.peak_color;
        if (!(color.alpha > 0.0F)) continue;
        paint.setColor4f(sk_color(color, opacity));
        canvas.drawRect(
            SkRect::MakeXYWH(piece.rect.x, piece.rect.y, piece.rect.width, piece.rect.height),
            paint);
    }
    return true;
}

SkPath sk_path(const PathGeometry& path, float x, float y) {
    SkPathBuilder builder(path.fill_rule == FillRule::evenodd ? SkPathFillType::kEvenOdd
                                                              : SkPathFillType::kWinding);
    std::size_t offset = 0;
    for (const auto verb : path.verbs) {
        const float* v = path.values.data() + offset;
        offset += path_verb_arity(verb);
        switch (verb) {
        case PathVerb::move: builder.moveTo(x + v[0], y + v[1]); break;
        case PathVerb::line: builder.lineTo(x + v[0], y + v[1]); break;
        case PathVerb::quadratic: builder.quadTo(x + v[0], y + v[1], x + v[2], y + v[3]); break;
        case PathVerb::cubic:
            builder.cubicTo(x + v[0], y + v[1], x + v[2], y + v[3], x + v[4], y + v[5]);
            break;
        case PathVerb::arc:
            // SVG's sweep flag 1 is clockwise in y-down space, Skia's kCW.
            builder.arcTo({v[0], v[1]}, v[2],
                          v[3] != 0.0F ? SkPathBuilder::kLarge_ArcSize
                                       : SkPathBuilder::kSmall_ArcSize,
                          v[4] != 0.0F ? SkPathDirection::kCW : SkPathDirection::kCCW,
                          {x + v[5], y + v[6]});
            break;
        case PathVerb::close: builder.close(); break;
        }
    }
    return builder.detach();
}

SkPath sk_path(const PaintCommand& command) {
    return sk_path(*command.path, command.bounds.x, command.bounds.y);
}

SkPaint::Join sk_join(StrokeJoin join) {
    switch (join) {
    case StrokeJoin::miter: return SkPaint::kMiter_Join;
    case StrokeJoin::round: return SkPaint::kRound_Join;
    case StrokeJoin::bevel: return SkPaint::kBevel_Join;
    }
    return SkPaint::kMiter_Join;
}

SkPaint::Cap sk_cap(StrokeCap cap) {
    switch (cap) {
    case StrokeCap::butt: return SkPaint::kButt_Cap;
    case StrokeCap::round: return SkPaint::kRound_Cap;
    case StrokeCap::square: return SkPaint::kSquare_Cap;
    }
    return SkPaint::kButt_Cap;
}

bool path_is_drawable(const PathGeometry& path, const Color& fill, std::string* reason) {
    if (!path_is_valid(path, reason)) return false;
    if (!std::isfinite(fill.red) || !std::isfinite(fill.green) || !std::isfinite(fill.blue) ||
        !std::isfinite(fill.alpha)) {
        set_error(reason, "the fill colour is not finite");
        return false;
    }
    return true;
}

bool draw_path(SkCanvas& canvas, const PaintCommand& command, float opacity,
               FrameResources& resources, std::string* error) {
    if (!command.path) {
        set_error(error, "path " + command.node_id + " has no geometry");
        return false;
    }
    const auto& path = *command.path;
    const auto& fill = command.fill;
    std::string reason;
    if (!path_is_drawable(path, fill, &reason)) {
        set_error(error, "path " + command.node_id + " cannot be drawn: " + reason);
        return false;
    }
    if (path.verbs.empty()) return true;
    const SkPath outline = sk_path(command);

    if (fill.alpha > 0.0F) {
        SkPaint paint;
        paint.setAntiAlias(path.antialias);
        paint.setColor4f(sk_color(fill, opacity));
        canvas.drawPath(outline, paint);
    }
    if (const auto box = path_gradient_box(command)) {
        for (const auto& declared : command.fill_gradients) {
            auto shader =
                linear_gradient_shader(resolve_linear_gradient(*box, declared), opacity,
                                       resources, error);
            if (!shader) return false;
            SkPaint paint;
            paint.setAntiAlias(path.antialias);
            paint.setShader(std::move(shader));
            canvas.drawPath(outline, paint);
        }
    }

    const auto& stroke = path.stroke;
    const bool has_gradient_stroke = stroke.width > 0.0F && stroke.gradient.has_value();
    if (stroke.width > 0.0F && stroke.color.alpha > 0.0F && !has_gradient_stroke) {
        SkPaint paint;
        paint.setAntiAlias(path.antialias);
        paint.setColor4f(sk_color(stroke.color, opacity));
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeWidth(stroke.width);
        paint.setStrokeJoin(sk_join(stroke.join));
        paint.setStrokeCap(sk_cap(stroke.cap));
        paint.setStrokeMiter(stroke.miter_limit);
        if (!stroke.dash_array.empty()) {
            // An odd-length dash array repeats once, as in SVG.
            std::vector<SkScalar> intervals(stroke.dash_array.begin(), stroke.dash_array.end());
            if (intervals.size() % 2U != 0U) {
                intervals.insert(intervals.end(), stroke.dash_array.begin(),
                                 stroke.dash_array.end());
            }
            auto dashes = SkDashPathEffect::Make(intervals, stroke.dash_offset);
            if (!dashes) {
                set_error(error,
                          "Skia could not build the dash pattern of path " + command.node_id);
                return false;
            }
            paint.setPathEffect(std::move(dashes));
        }
        canvas.drawPath(outline, paint);
    }
    if (const auto stroke_box = has_gradient_stroke ? path_stroke_gradient_box(command)
                                                    : std::nullopt) {
        SkPaint paint;
        paint.setAntiAlias(path.antialias);
        auto shader = linear_gradient_shader(resolve_linear_gradient(*stroke_box, *stroke.gradient),
                                             opacity, resources, error);
        if (!shader) return false;
        paint.setShader(std::move(shader));
        paint.setStyle(SkPaint::kStroke_Style);
        paint.setStrokeWidth(stroke.width);
        paint.setStrokeJoin(sk_join(stroke.join));
        paint.setStrokeCap(sk_cap(stroke.cap));
        paint.setStrokeMiter(stroke.miter_limit);
        if (!stroke.dash_array.empty()) {
            std::vector<SkScalar> intervals(stroke.dash_array.begin(), stroke.dash_array.end());
            if (intervals.size() % 2U != 0U) {
                intervals.insert(intervals.end(), stroke.dash_array.begin(),
                                 stroke.dash_array.end());
            }
            auto dashes = SkDashPathEffect::Make(intervals, stroke.dash_offset);
            if (!dashes) {
                set_error(error,
                          "Skia could not build the dash pattern of path " + command.node_id);
                return false;
            }
            paint.setPathEffect(std::move(dashes));
        }
        canvas.drawPath(outline, paint);
    }
    return true;
}

bool stroke_paint(SkPaint& paint, const PathStroke& stroke, const std::string& node_id,
                  std::string* error) {
    paint.setStyle(SkPaint::kStroke_Style);
    paint.setStrokeWidth(stroke.width);
    paint.setStrokeJoin(sk_join(stroke.join));
    paint.setStrokeCap(sk_cap(stroke.cap));
    paint.setStrokeMiter(stroke.miter_limit);
    if (stroke.dash_array.empty()) return true;
    std::vector<SkScalar> intervals(stroke.dash_array.begin(), stroke.dash_array.end());
    if (intervals.size() % 2U != 0U) {
        intervals.insert(intervals.end(), stroke.dash_array.begin(), stroke.dash_array.end());
    }
    auto dashes = SkDashPathEffect::Make(intervals, stroke.dash_offset);
    if (!dashes) {
        set_error(error, "Skia could not build a dash pattern of vector " + node_id);
        return false;
    }
    paint.setPathEffect(std::move(dashes));
    return true;
}

// A gradient resolves against the unit box of its own gradient space, which
// the paint's gradient transform maps into the operation's coordinates.
bool vector_paint(SkPaint& paint, const VectorPaint& source, float opacity,
                  FrameResources& resources, std::string* error) {
    if (!source.gradient) {
        paint.setColor4f(sk_color(source.color, opacity));
        return true;
    }
    auto shader = linear_gradient_shader(
        resolve_linear_gradient({0.0F, 0.0F, 1.0F, 1.0F}, *source.gradient), opacity, resources,
        error);
    if (!shader) return false;
    paint.setShader(shader->makeWithLocalMatrix(sk_matrix(source.gradient_transform)));
    return true;
}

// Draws a compiled vector asset: its view box stretched onto the command's
// box, each group clipped and composited as one layer, and each path filled
// and then stroked, as SVG paints them.
bool draw_vector(SkCanvas& canvas, const PaintCommand& command, float opacity,
                 FrameResources& resources, std::string* error) {
    if (!command.vector) {
        set_error(error, "vector " + command.node_id + " has no compiled asset");
        return false;
    }
    const auto& asset = *command.vector;
    std::string reason;
    if (!vector_asset_is_valid(asset, &reason)) {
        set_error(error, "vector " + command.node_id + " cannot be drawn: " + reason);
        return false;
    }
    const auto& box = command.bounds;
    if (!(box.width > 0.0F) || !(box.height > 0.0F)) return true;
    const int saved = canvas.save();
    canvas.concat(sk_matrix(vector_view_box_transform(box, asset.view_box)));
    std::vector<int> groups;
    const auto fail = [&] {
        canvas.restoreToCount(saved);
        return false;
    };
    for (const auto& op : asset.ops) {
        if (op.kind == VectorOp::Kind::push_group) {
            groups.push_back(canvas.save());
            if (!is_identity(op.transform)) canvas.concat(sk_matrix(op.transform));
            if (op.clip) canvas.clipPath(sk_path(*op.clip, 0.0F, 0.0F), SkClipOp::kIntersect, true);
            if (op.opacity < 1.0F) {
                canvas.saveLayerAlphaf(nullptr, op.opacity);
                ++resources.layers;
            }
            continue;
        }
        if (op.kind == VectorOp::Kind::pop_group) {
            canvas.restoreToCount(groups.back());
            groups.pop_back();
            continue;
        }
        const bool fills = vector_op_fills(op);
        const bool strokes = vector_op_strokes(op);
        if (!fills && !strokes) continue;
        const int drawn = canvas.save();
        if (!is_identity(op.transform)) canvas.concat(sk_matrix(op.transform));
        const SkPath outline = sk_path(*op.path, 0.0F, 0.0F);
        if (fills) {
            SkPaint paint;
            paint.setAntiAlias(op.path->antialias);
            if (!vector_paint(paint, op.fill, opacity, resources, error)) return fail();
            canvas.drawPath(outline, paint);
        }
        if (strokes) {
            SkPaint paint;
            paint.setAntiAlias(op.path->antialias);
            if (!vector_paint(paint, op.stroke, opacity, resources, error) ||
                !stroke_paint(paint, op.path->stroke, command.node_id, error)) {
                return fail();
            }
            canvas.drawPath(outline, paint);
        }
        canvas.restoreToCount(drawn);
    }
    canvas.restoreToCount(saved);
    return true;
}

bool draw_image(SkCanvas& canvas, const PaintCommand& command, float opacity,
                FrameResources& resources, std::string* error) {
    const auto& box = command.bounds;
    if (!command.image) {
        set_error(error, "image " + command.node_id + " has no image reference");
        return false;
    }
    if (box.width <= 0.0F || box.height <= 0.0F) return true;
    const auto rect = SkRect::MakeXYWH(box.x, box.y, box.width, box.height);
    const auto clip = rounded_rect(rect, command.corner_radii);
    const auto fill_box = [&](const Color& color) {
        if (color.alpha <= 0.0F) return;
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setColor4f(sk_color(color, opacity));
        canvas.drawRRect(clip, paint);
    };
    fill_box(command.fill);
    if (!command.image_asset) {
        fill_box(kMissingImagePlaceholder);
        return true;
    }
    const auto& asset = *command.image_asset;
    const auto placement = image_placement(*command.image, asset.width, asset.height, box);
    if (!placement) return true;
    auto texture = image_asset_texture(command.image_asset, resources, error);
    if (!texture) return false;
    const int saved = canvas.save();
    if (is_rounded(command.corner_radii)) canvas.clipRRect(clip, true);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setAlphaf(opacity);
    const auto sampling = command.image->sampling == ImageSampling::nearest
        ? SkSamplingOptions(SkFilterMode::kNearest)
        : SkSamplingOptions(SkFilterMode::kLinear);
    const auto& source = placement->source;
    const auto& destination = placement->destination;
    canvas.drawImageRect(texture.get(),
                         SkRect::MakeXYWH(source.x, source.y, source.width, source.height),
                         SkRect::MakeXYWH(destination.x, destination.y, destination.width,
                                          destination.height),
                         sampling, &paint, SkCanvas::kStrict_SrcRectConstraint);
    canvas.restoreToCount(saved);
    return true;
}

// Folding is exact when the command's paint operations do not overlap; text
// accepts the double blend of glyphs that overlap one another.
bool opacity_folds_into_paint(const PaintCommand& command) {
    if (command.kind == PaintCommand::Kind::rectangle) {
        const std::size_t fills =
            (command.fill.alpha > 0.0F ? 1U : 0U) + command.fill_gradients.size();
        return command.box_shadows.size() <= 1U && fills <= 1U;
    }
    if (command.kind == PaintCommand::Kind::path) {
        if (!command.path) return true;
        const auto& stroke = command.path->stroke;
        const bool stroked = stroke.width > 0.0F &&
            (stroke.color.alpha > 0.0F || stroke.gradient.has_value());
        const std::size_t operations = (command.fill.alpha > 0.0F ? 1U : 0U) +
                                       command.fill_gradients.size() + (stroked ? 1U : 0U);
        return operations <= 1U;
    }
    if (command.kind == PaintCommand::Kind::image) {
        // The image, or its placeholder, over a visible fill is two operations.
        return command.fill.alpha <= 0.0F;
    }
    if (command.kind == PaintCommand::Kind::vector) {
        if (!command.vector) return true;
        const auto count = vector_paint_count(*command.vector);
        return count.paints <= 1U && !count.grouped;
    }
    if (command.kind == PaintCommand::Kind::text) {
        if (command.text_runs.empty()) return !command.underline && !command.strikethrough;
        return std::none_of(command.text_runs.begin(), command.text_runs.end(),
            [](const TextRun& run) { return run.style.underline || run.style.strikethrough; });
    }
    return false;
}

bool composites_own_layer(const PaintCommand& command) {
    if (!draws_content(command.kind) || command.kind == PaintCommand::Kind::text) return false;
    const float opacity = std::clamp(command.opacity, 0.0F, 1.0F);
    return opacity > 0.0F && opacity < 1.0F && !opacity_folds_into_paint(command);
}

bool visible(const PaintCommand& command) {
    return draws_content(command.kind) && std::clamp(command.opacity, 0.0F, 1.0F) > 0.0F;
}

bool path_paints(const PaintCommand& command) {
    if (command.kind != PaintCommand::Kind::path || !command.path || !visible(command)) {
        return false;
    }
    const auto& path = *command.path;
    const bool stroked = path.stroke.width > 0.0F &&
        (path.stroke.color.alpha > 0.0F || path.stroke.gradient.has_value());
    return !path.verbs.empty() &&
           (command.fill.alpha > 0.0F || !command.fill_gradients.empty() || stroked);
}

// A vector asset paints paths, so its antialiased edges are enclosed whole
// like a path's.
bool vector_paints(const PaintCommand& command) {
    return command.kind == PaintCommand::Kind::vector && command.vector && visible(command) &&
           vector_paint_count(*command.vector).paints > 0U;
}

bool interpolates_colour(const PaintCommand& command) {
    if (!visible(command)) return false;
    if (command.kind == PaintCommand::Kind::vector) {
        return command.vector && vector_paint_count(*command.vector).gradients;
    }
    if (command.kind == PaintCommand::Kind::mesh) {
        return command.mesh && !command.mesh->indices.empty();
    }
    if (!command.fill_gradients.empty()) return true;
    return command.kind == PaintCommand::Kind::path && command.path &&
        command.path->stroke.width > 0.0F && command.path->stroke.gradient.has_value();
}

// The opacity a command's own paint carries: its opacity, unless it is drawn
// through a layer of its own because the opacity cannot fold into its paint.
float own_paint_opacity(const PaintCommand& command) {
    const float opacity = std::clamp(command.opacity, 0.0F, 1.0F);
    return opacity < 1.0F && !opacity_folds_into_paint(command) ? 1.0F : opacity;
}

bool paint_command(SkCanvas& canvas, const PaintCommand& command,
                   std::string_view directory, FrameResources& resources,
                   std::string* error, ParagraphSlot* paragraph = nullptr) {
    if (command.kind == PaintCommand::Kind::begin_layer) {
        SkPaint group;
        group.setAlphaf(std::clamp(command.opacity, 0.0F, 1.0F));
        group.setBlendMode(sk_blend_mode(command.blend_mode));
        if (command.layer_unbounded) {
            canvas.saveLayer(nullptr, &group);
        } else {
            const auto bounds = layer_rect(command.bounds);
            canvas.saveLayer(&bounds, &group);
        }
        ++resources.layers;
        return true;
    }
    if (command.kind == PaintCommand::Kind::end_layer ||
        command.kind == PaintCommand::Kind::end_clip ||
        command.kind == PaintCommand::Kind::end_mask) {
        canvas.restore();
        return true;
    }
    if (command.kind == PaintCommand::Kind::begin_clip) {
        canvas.save();
        // The clip is in the node's coordinates; the commands that follow
        // carry their own transforms, so only the clip takes this one.
        const SkM44 frame = canvas.getLocalToDevice();
        if (!is_identity(command.transform)) canvas.concat(sk_matrix(command.transform));
        if (command.path) {
            canvas.clipPath(sk_path(command), SkClipOp::kIntersect, true);
        } else {
            const auto& box = command.clip_rect;
            const auto rect = SkRect::MakeXYWH(box.x, box.y, box.width, box.height);
            if (is_rounded(command.corner_radii)) {
                canvas.clipRRect(rounded_rect(rect, command.corner_radii), SkClipOp::kIntersect,
                                 true);
            } else {
                canvas.clipRect(rect, SkClipOp::kIntersect, true);
            }
        }
        canvas.setMatrix(frame);
        return true;
    }
    if (command.kind == PaintCommand::Kind::begin_mask) {
        // The mask renders into its own layer, which then keeps the enclosing
        // group's pixels in proportion to its coverage (destination-in). The
        // layer is unbounded so the group is cleared wherever the mask draws
        // nothing.
        SkPaint coverage;
        coverage.setBlendMode(SkBlendMode::kDstIn);
        if (command.mask_mode == MaskMode::luminance) {
            coverage.setColorFilter(SkLumaColorFilter::Make());
        }
        canvas.saveLayer(nullptr, &coverage);
        ++resources.layers;
        return true;
    }
    if (command.kind == PaintCommand::Kind::text &&
        command.text.empty() && command.text_runs.empty()) {
        return true;
    }
    if (!draws_content(command.kind)) return true;
    const float opacity = std::clamp(command.opacity, 0.0F, 1.0F);
    if (opacity <= 0.0F) return true;

    const int saved = canvas.save();
    if (!is_identity(command.transform)) canvas.concat(sk_matrix(command.transform));
    const float paint_opacity = own_paint_opacity(command);
    const bool layered = paint_opacity != opacity;
    if (layered && command.kind != PaintCommand::Kind::text) {
        const auto bounds = layer_rect(command.kind == PaintCommand::Kind::plot
                                           ? plot_grid_rect(command.bounds, resources.scale)
                                           : paint_extent(command).rect);
        canvas.saveLayerAlphaf(&bounds, opacity);
        ++resources.layers;
    }
    bool drawn = true;
    if (command.kind == PaintCommand::Kind::mesh) {
        drawn = draw_mesh(canvas, command, resources, error);
    } else if (command.kind == PaintCommand::Kind::rectangle) {
        drawn = draw_rectangle(canvas, command, paint_opacity, resources, error);
    } else if (command.kind == PaintCommand::Kind::path) {
        drawn = draw_path(canvas, command, paint_opacity, resources, error);
    } else if (command.kind == PaintCommand::Kind::image) {
        drawn = draw_image(canvas, command, paint_opacity, resources, error);
    } else if (command.kind == PaintCommand::Kind::vector) {
        drawn = draw_vector(canvas, command, paint_opacity, resources, error);
    } else if (command.kind == PaintCommand::Kind::plot) {
        drawn = draw_plot(canvas, command, paint_opacity, resources, error);
    } else {
        drawn = draw_text(canvas, command, paint_opacity, layered ? opacity : 1.0F,
                          directory, resources, paragraph, error);
    }
    canvas.restoreToCount(saved);
    return drawn;
}

using Extent = std::optional<PixelRect>;

constexpr std::int32_t kExtentMargin = 2;

Extent pixel_extent(const std::optional<Rect>& painted, float scale) {
    if (!painted) return PixelRect{};
    const auto pixels = to_pixel_rect(*painted, scale);
    if (!pixels) return std::nullopt;
    if (pixels->empty()) return PixelRect{};
    return PixelRect{pixels->left - kExtentMargin, pixels->top - kExtentMargin,
                     pixels->right + kExtentMargin, pixels->bottom + kExtentMargin};
}

bool sane_box(const Rect& rect) {
    return std::isfinite(rect.x) && std::isfinite(rect.y) &&
        std::isfinite(rect.width) && std::isfinite(rect.height) &&
        rect.width >= 0.0F && rect.height >= 0.0F;
}

// Lowering bounds a plot by a margin that holds its snapped grid at scales of
// 0.25 and above. Below that the grid can leave the margin, so a layer that
// holds a plot is left unbounded.
void unbound_plot_layers(std::vector<PaintCommand>& commands, float scale) {
    if (!(scale < 0.25F)) return;
    std::vector<std::size_t> open;
    for (std::size_t index = 0; index < commands.size(); ++index) {
        const auto kind = commands[index].kind;
        if (kind == PaintCommand::Kind::begin_layer) {
            open.push_back(index);
        } else if (kind == PaintCommand::Kind::end_layer) {
            if (!open.empty()) open.pop_back();
        } else if (kind == PaintCommand::Kind::plot) {
            for (const auto layer : open) commands[layer].layer_unbounded = true;
        }
    }
}

// A command whose box is not finite has no known extent and is always drawn.
Extent command_extent(const PaintCommand& command, const Rect& frame, float scale) {
    static const DamagePropagation propagation;
    if (!sane_box(command.bounds) || !draws_content(command.kind)) return std::nullopt;
    SceneNode painted;
    painted.bounds = command.bounds;
    Rect box = command.bounds;
    if (command.kind == PaintCommand::Kind::plot) box = plot_grid_rect(command.bounds, scale);
    switch (command.kind) {
        case PaintCommand::Kind::rectangle:
            painted.kind = SceneNode::Kind::rectangle;
            painted.box_shadows = command.box_shadows;
            break;
        case PaintCommand::Kind::text:
            painted.kind = SceneNode::Kind::text;
            painted.text = command.text;
            painted.text_runs = command.text_runs;
            painted.text_layout = command.text_layout;
            painted.font_size = command.font_size;
            break;
        case PaintCommand::Kind::mesh:
            painted.kind = SceneNode::Kind::mesh;
            painted.mesh = command.mesh;
            break;
        case PaintCommand::Kind::path:
            painted.kind = SceneNode::Kind::path;
            painted.path = command.path;
            break;
        case PaintCommand::Kind::image:
            painted.kind = SceneNode::Kind::image;
            painted.image = command.image;
            break;
        case PaintCommand::Kind::vector:
            painted.kind = SceneNode::Kind::vector;
            painted.vector = command.vector;
            break;
        case PaintCommand::Kind::plot:
            painted.kind = SceneNode::Kind::plot;
            painted.plot = command.plot;
            break;
        case PaintCommand::Kind::begin_layer:
        case PaintCommand::Kind::end_layer:
        case PaintCommand::Kind::begin_clip:
        case PaintCommand::Kind::end_clip:
        case PaintCommand::Kind::begin_mask:
        case PaintCommand::Kind::end_mask:
            return std::nullopt;
    }
    return pixel_extent(
        transformed_paint_bounds(painted, box, command.transform, frame, propagation),
        scale);
}

std::vector<Extent> paint_command_extents(
    const Scene& scene, const std::vector<PaintCommand>& commands, float scale) {
    const Rect frame{0.0F, 0.0F, scene.width, scene.height};
    std::vector<Extent> extents;
    extents.reserve(commands.size());
    for (const auto& command : commands) {
        extents.push_back(command_extent(command, frame, scale));
    }
    return extents;
}

// The device pixels a clip can let through: its shape's box under the clip's
// transform, outset like a command extent.
Extent clip_region_extent(const PaintCommand& command, float scale) {
    if (!sane_box(command.bounds) || !sane_box(command.clip_rect)) return std::nullopt;
    const NodeClip clip{
        .rect = {command.clip_rect.x - command.bounds.x, command.clip_rect.y - command.bounds.y,
                 command.clip_rect.width, command.clip_rect.height},
        .path = command.path,
    };
    return pixel_extent(
        transformed_bounds(command.transform, clip_extent(clip, command.bounds.x, command.bounds.y)),
        scale);
}

// The union of the extents drawn between `begin` and the command that closes
// it, which nests with its own kind. Clip and mask brackets draw nothing.
PixelRect region_area(const std::vector<PaintCommand>& commands, const std::vector<Extent>& extents,
                      std::size_t begin, PaintCommand::Kind open, PaintCommand::Kind close,
                      const PixelRect& target) {
    PixelRect area{};
    std::size_t depth = 0;
    for (std::size_t index = begin + 1; index < commands.size(); ++index) {
        const auto kind = commands[index].kind;
        if (kind == open) {
            ++depth;
            continue;
        }
        if (kind == close) {
            if (depth == 0) break;
            --depth;
            continue;
        }
        if (!draws_content(kind)) continue;
        area = bounding_union(area, extents[index] ? *extents[index] : target);
    }
    return area;
}

bool is_effect_layer(const PaintCommand& command);
Extent effect_paint_extent(const PaintCommand& layer, float scale);
Extent backdrop_sample_extent(const PaintCommand& layer, float scale);

bool close_over_layers(const Scene& scene, const std::vector<PaintCommand>& commands, float scale,
                       const PixelRect& target, const std::vector<char>& composited,
                       std::vector<PixelRect>& rects) {
    if (rects.empty()) return true;
    std::vector<PixelRect> layers;
    std::vector<Extent> extents;
    for (std::size_t begin = 0; begin < commands.size(); ++begin) {
        // An effect group's filters and backdrop do not reproduce through a
        // partial clip, cached or not: its whole painted area, and the area
        // its backdrop samples, are redrawn together.
        if (is_effect_layer(commands[begin]) && (enclose_effects || enclose_backdrops)) {
            PixelRect area{};
            if (enclose_effects) {
                const auto painted = effect_paint_extent(commands[begin], scale);
                area = intersection(painted ? *painted : target, target);
            }
            const auto sample = backdrop_sample_extent(commands[begin], scale);
            if (enclose_backdrops && (!sample || !sample->empty())) {
                const auto painted = effect_paint_extent(commands[begin], scale);
                area = bounding_union(area, intersection(sample ? *sample : target, target));
                area = bounding_union(area, intersection(painted ? *painted : target, target));
            }
            if (!area.empty()) layers.push_back(area);
        }
        if (composited[begin] != 0) continue;
        const auto& command = commands[begin];
        const bool transformed_blur =
            command.kind == PaintCommand::Kind::rectangle && !is_identity(command.transform) &&
            std::any_of(command.box_shadows.begin(), command.box_shadows.end(),
                        [](const BoxShadow& shadow) { return shadow.blur_radius > 0.0F; });
        const bool whole =
            transformed_blur || (enclose_own_layers && composites_own_layer(command)) ||
            (enclose_paths && path_paints(command)) ||
            (enclose_interpolated_fills && interpolates_colour(command)) ||
            (enclose_images && command.kind == PaintCommand::Kind::image && visible(command)) ||
            (enclose_vector_assets && vector_paints(command));
        const bool group_layer =
            enclose_group_layers && command.kind == PaintCommand::Kind::begin_layer;
        const bool clip_region = enclose_clips && command.kind == PaintCommand::Kind::begin_clip;
        if (!group_layer && !clip_region && !whole) continue;
        if (extents.empty()) extents = paint_command_extents(scene, commands, scale);
        if (whole) {
            if (extents[begin] && extents[begin]->empty()) continue;
            layers.push_back(intersection(extents[begin] ? *extents[begin] : target, target));
            continue;
        }
        if (group_layer) {
            layers.push_back(intersection(
                region_area(commands, extents, begin, PaintCommand::Kind::begin_layer,
                            PaintCommand::Kind::end_layer, target),
                target));
            continue;
        }
        const PixelRect drawn = region_area(commands, extents, begin, PaintCommand::Kind::begin_clip,
                                            PaintCommand::Kind::end_clip, target);
        const auto shape = clip_region_extent(command, scale);
        layers.push_back(intersection(shape ? intersection(drawn, *shape) : drawn, target));
    }
    if (layers.empty()) return true;
    rects = enclose_whole_areas(std::move(rects), layers, target);
    std::int64_t area = 0;
    for (const auto& rect : rects) area += rect.area();
    return area < target.area();
}

bool same_color(const Color& a, const Color& b) {
    return std::memcmp(&a, &b, sizeof(Color)) == 0;
}

bool environment_flag_on(const char* name) {
    const char* raw = std::getenv(name);
    if (raw == nullptr) return false;
    const std::string_view text(raw);
    return text == "1" || text == "true" || text == "TRUE" || text == "yes" || text == "on" ||
        text == "ON";
}

constexpr int kDamageOverlayStroke = 2;

void draw_damage_overlay(SkCanvas& canvas, const std::vector<PixelRect>& rects, bool full) {
    const int saved = canvas.save();
    canvas.resetMatrix();
    SkPaint outline;
    outline.setAntiAlias(false);
    outline.setStyle(SkPaint::kStroke_Style);
    outline.setStrokeWidth(static_cast<float>(kDamageOverlayStroke));
    const SkColor color = full ? SkColorSetARGB(0xC0, 0xFF, 0x8A, 0x00)
                               : SkColorSetARGB(0xC0, 0xFF, 0x2D, 0x95);
    outline.setColor(color);
    SkPaint solid;
    solid.setAntiAlias(false);
    solid.setColor(color);
    constexpr int kInset = kDamageOverlayStroke / 2;
    for (const auto& rect : rects) {
        if (rect.empty()) continue;
        const auto bounds = SkRect::Make(
            SkIRect::MakeLTRB(rect.left, rect.top, rect.right, rect.bottom));
        if (rect.width() <= 2 * kDamageOverlayStroke || rect.height() <= 2 * kDamageOverlayStroke) {
            canvas.drawRect(bounds, solid);
            continue;
        }
        canvas.drawRect(bounds.makeInset(static_cast<float>(kInset), static_cast<float>(kInset)),
                        outline);
    }
    canvas.restoreToCount(saved);
}

struct GpuTimer final {
    std::uint64_t frame = 0;
    bool available = false;
    std::uint64_t nanoseconds = 0;
};

struct GpuTimerContext final {
    std::shared_ptr<GpuTimer> timer;
    std::uint64_t frame = 0;
};

void record_gpu_time(skgpu::graphite::GpuFinishedContext context,
                     skgpu::CallbackResult result, const skgpu::GpuStats& stats) {
    std::unique_ptr<GpuTimerContext> owner(static_cast<GpuTimerContext*>(context));
    if (!owner || !owner->timer || result != skgpu::CallbackResult::kSuccess) return;
    if (owner->frame < owner->timer->frame) return;
    owner->timer->frame = owner->frame;
    owner->timer->available = stats.elapsedTime > 0;
    owner->timer->nanoseconds = stats.elapsedTime;
}

// The area a text command's glyphs can cover, before its transform: the
// measured paragraph plus one font size of overhang on every side, the same
// bound `draw_text` gives a faded text layer.
// The paragraph is shaped into `slot`, exactly as `draw_text` would shape it,
// so drawing the command afterwards reuses it.
std::optional<Rect> measured_text_extent(const PaintCommand& command,
                                         std::string_view directory, ParagraphSlot& slot,
                                         std::string* error) {
    if (!slot.paragraph &&
        !build_text_paragraph(
            paragraph_key(command, text_draw_runs(command, own_paint_opacity(command)), directory),
            slot, error)) {
        return std::nullopt;
    }
    const auto& metrics = slot.metrics;
    float overhang = command.font_size;
    for (const auto& run : command.text_runs) overhang = std::max(overhang, run.style.font_size);
    return Rect{
        command.bounds.x - overhang,
        command.bounds.y - overhang,
        std::max(command.bounds.width, metrics.width) + overhang * 2.0F,
        std::max(command.bounds.height, metrics.ascent + metrics.descent) + overhang * 2.0F,
    };
}

// A layer image and where it sits on the target, in device pixels.
struct LayerImage final {
    sk_sp<SkImage> image;
    PixelRect extent{};
};

bool is_effect_layer(const PaintCommand& command) {
    return command.kind == PaintCommand::Kind::begin_layer && !command.effects.empty();
}

// One past the `end_layer` that closes the layer opened at `begin`.
std::size_t layer_end(const std::vector<PaintCommand>& commands, std::size_t begin) {
    std::size_t depth = 0;
    for (std::size_t index = begin + 1U; index < commands.size(); ++index) {
        if (commands[index].kind == PaintCommand::Kind::begin_layer) {
            ++depth;
        } else if (commands[index].kind == PaintCommand::Kind::end_layer) {
            if (depth == 0U) return index + 1U;
            --depth;
        }
    }
    return commands.size();
}

// The device pixels an effect layer can paint, or `std::nullopt` when it is
// unbounded or its area is not finite.
Extent effect_paint_extent(const PaintCommand& layer, float scale) {
    if (layer.layer_unbounded || !sane_box(layer.bounds)) return std::nullopt;
    return pixel_extent(layer.bounds, scale);
}

// The device pixels a backdrop effect samples: the node's box under its
// transform grown by the chain's backdrop reach. Empty without a backdrop.
Extent backdrop_sample_extent(const PaintCommand& layer, float scale) {
    const auto chain = effect_chain_cost(layer.effects);
    if (!chain.total.backdrop) return PixelRect{};
    if (!sane_box(layer.effect_box)) return std::nullopt;
    const Rect box = transformed_bounds(layer.transform, layer.effect_box);
    const float reach = chain.total.backdrop_reach;
    return pixel_extent(Rect{box.x - reach, box.y - reach, box.width + 2.0F * reach,
                             box.height + 2.0F * reach},
                        scale);
}

// The SVG `saturate` matrix, with Rec. 709 luminance.
std::array<float, 20> saturation_matrix(float amount) {
    const float s = amount;
    return {
        0.213F + 0.787F * s, 0.715F - 0.715F * s, 0.072F - 0.072F * s, 0.0F, 0.0F,
        0.213F - 0.213F * s, 0.715F + 0.285F * s, 0.072F - 0.072F * s, 0.0F, 0.0F,
        0.213F - 0.213F * s, 0.715F - 0.715F * s, 0.072F + 0.928F * s, 0.0F, 0.0F,
        0.0F, 0.0F, 0.0F, 1.0F, 0.0F,
    };
}

bool is_filter_effect(const NodeEffect& effect) {
    return effect.kind == EffectKind::blur || effect.kind == EffectKind::color_matrix ||
           effect.kind == EffectKind::drop_shadow;
}

// The image filter for the first `count` filter effects of a chain, in
// device pixels. Null when the chain has no filter effect.
sk_sp<SkImageFilter> filter_chain(const std::vector<NodeEffect>& effects, float scale,
                                  std::size_t count = std::numeric_limits<std::size_t>::max()) {
    sk_sp<SkImageFilter> filter;
    std::size_t applied = 0;
    for (const auto& effect : effects) {
        if (!is_filter_effect(effect)) continue;
        if (applied == count) break;
        ++applied;
        const float sigma = effect.sigma * scale;
        switch (effect.kind) {
        case EffectKind::blur:
            if (sigma > 0.0F) {
                filter = SkImageFilters::Blur(sigma, sigma, SkTileMode::kDecal, filter);
            }
            break;
        case EffectKind::color_matrix:
            filter = SkImageFilters::ColorFilter(SkColorFilters::Matrix(effect.matrix.data()),
                                                 filter);
            break;
        case EffectKind::drop_shadow:
            filter = SkImageFilters::DropShadow(effect.offset_x * scale, effect.offset_y * scale,
                                                sigma, sigma, sk_color(effect.color), nullptr,
                                                filter);
            break;
        case EffectKind::backdrop_blur:
        case EffectKind::material:
            break;
        }
    }
    return filter;
}

// What a node's backdrop effect draws beneath its group: the filter applied
// to the backdrop and the tint laid over it.
struct BackdropPaint final {
    sk_sp<SkImageFilter> filter;
    Color tint = Color::rgba(0.0F, 0.0F, 0.0F, 0.0F);
    bool present = false;
};

BackdropPaint backdrop_paint(const std::vector<NodeEffect>& effects, float scale) {
    BackdropPaint paint;
    for (const auto& effect : effects) {
        if (effect.kind == EffectKind::backdrop_blur) {
            paint.present = true;
            const float sigma = effect.sigma * scale;
            if (sigma > 0.0F) {
                paint.filter = SkImageFilters::Blur(sigma, sigma, SkTileMode::kClamp, nullptr);
            }
            return paint;
        }
        if (effect.kind != EffectKind::material) continue;
        const auto material = MaterialRegistry::shared().find(effect.material);
        if (!material || material->recipe != MaterialRecipe::frosted_glass) continue;
        paint.present = true;
        const float sigma = material_uniform_value(*material, effect.values, "blur")[0] * scale;
        const float saturation = material_uniform_value(*material, effect.values, "saturation")[0];
        const auto tint = material_uniform_value(*material, effect.values, "tint");
        sk_sp<SkImageFilter> blurred;
        if (sigma > 0.0F) {
            blurred = SkImageFilters::Blur(sigma, sigma, SkTileMode::kClamp, nullptr);
        }
        const auto matrix = saturation_matrix(saturation);
        paint.filter = SkImageFilters::ColorFilter(SkColorFilters::Matrix(matrix.data()),
                                                   std::move(blurred));
        paint.tint = Color::rgba(tint[0], tint[1], tint[2], tint[3]);
        return paint;
    }
    return paint;
}

// Which parts of an effect group `composite_effects` draws.
struct EffectStages final {
    bool backdrop = true;
    bool content = true;
    std::size_t filters = std::numeric_limits<std::size_t>::max();
};

// Composites an effect group: first its backdrop effect within the node's
// box, then the group's image (when it has one) through its filter effects,
// cropped to the area the layer declares, with the group's opacity applied
// once over both. The canvas holds the frame's scale; the filters work in device pixels.
void composite_effects(SkCanvas& canvas, const PaintCommand& layer, const LayerImage* image,
                       float scale, FrameResources& resources, EffectStages stages = {}) {
    // The canvas holds a whole-pixel translation (an offscreen layer's
    // origin) times the frame's scale; device-pixel work happens under that
    // translation alone.
    const SkM44 frame = canvas.getLocalToDevice();
    const SkM44 base = SkM44::Translate(frame.rc(0, 3), frame.rc(1, 3));
    const int saved = canvas.save();
    const auto backdrop = backdrop_paint(layer.effects, scale);
    // Node opacity fades the group as a whole. With a backdrop effect the
    // group is drawn at full opacity into a copy of what lies beneath it, and
    // that copy is faded over the original once, so the tint cannot show
    // through the group's own opaque content.
    float opacity = std::clamp(layer.opacity, 0.0F, 1.0F);
    if (stages.backdrop && backdrop.present && opacity < 1.0F) {
        canvas.setMatrix(base);
        SkPaint fade;
        fade.setAlphaf(opacity);
        canvas.saveLayer(SkCanvas::SaveLayerRec(nullptr, &fade, nullptr,
                                                SkCanvas::kInitWithPrevious_SaveLayerFlag));
        ++resources.layers;
        canvas.setMatrix(frame);
        opacity = 1.0F;
    }
    if (stages.backdrop && backdrop.present) {
        const int clipped = canvas.save();
        canvas.setMatrix(base);
        canvas.scale(scale, scale);
        if (!is_identity(layer.transform)) canvas.concat(sk_matrix(layer.transform));
        const auto& box = layer.effect_box;
        const auto rect = SkRect::MakeXYWH(box.x, box.y, box.width, box.height);
        if (is_rounded(layer.corner_radii)) {
            canvas.clipRRect(rounded_rect(rect, layer.corner_radii), SkClipOp::kIntersect, true);
        } else {
            canvas.clipRect(rect, SkClipOp::kIntersect, true);
        }
        const SkM44 local = canvas.getLocalToDevice();
        canvas.setMatrix(base);
        if (backdrop.filter) {
            SkPaint fade;
            fade.setAlphaf(opacity);
            const SkCanvas::SaveLayerRec record(nullptr, opacity < 1.0F ? &fade : nullptr,
                                                backdrop.filter.get(), 0);
            canvas.saveLayer(record);
            canvas.restore();
            ++resources.layers;
        }
        if (backdrop.tint.alpha > 0.0F) {
            canvas.setMatrix(local);
            SkPaint tint;
            tint.setColor4f(sk_color(backdrop.tint, opacity));
            canvas.drawPaint(tint);
        }
        canvas.restoreToCount(clipped);
    }
    if (stages.content && image != nullptr && image->image) {
        canvas.setMatrix(base);
        SkPaint paint;
        paint.setAlphaf(opacity);
        // The group meets the backdrop by its node's blend mode. A mode that
        // empties the backdrop where the group draws nothing must reach the
        // whole backdrop, not only the image's rectangle, so it composites
        // through an unbounded layer as an uncached blended group does.
        const bool clears = blend_mode_clears_backdrop(layer.blend_mode);
        if (clears) {
            SkPaint group;
            group.setBlendMode(sk_blend_mode(layer.blend_mode));
            canvas.saveLayer(nullptr, &group);
            ++resources.layers;
        } else {
            paint.setBlendMode(sk_blend_mode(layer.blend_mode));
        }
        auto filter = filter_chain(layer.effects, scale, stages.filters);
        if (filter) {
            // The crop is the declared area rounded out, the pixels the damage
            // model attributes to the group, so an effect that fills its area
            // (a colour matrix that lifts alpha) stops where its damage does.
            const auto area = layer.layer_unbounded || !sane_box(layer.bounds)
                                  ? std::nullopt
                                  : to_pixel_rect(layer.bounds, scale);
            if (area) {
                filter = SkImageFilters::Crop(
                    SkRect::Make(SkIRect::MakeLTRB(area->left, area->top, area->right,
                                                   area->bottom)),
                    SkTileMode::kDecal, std::move(filter));
            }
            paint.setImageFilter(std::move(filter));
        }
        canvas.drawImage(image->image, static_cast<float>(image->extent.left),
                         static_cast<float>(image->extent.top), SkSamplingOptions(), &paint);
        if (clears) canvas.restore();
    } else if (stages.content && blend_mode_clears_backdrop(layer.blend_mode)) {
        // A clearing group with nothing to draw still empties the backdrop.
        canvas.setMatrix(base);
        SkPaint group;
        group.setBlendMode(sk_blend_mode(layer.blend_mode));
        canvas.saveLayer(nullptr, &group);
        canvas.restore();
        ++resources.layers;
    }
    canvas.restoreToCount(saved);
}

// Replay effect groups onto raster images so their composition shares the
// same filters, backdrop, masks and blend modes as the Graphite renderer.
bool paint_raster_members(SkCanvas& canvas, const std::vector<PaintCommand>& commands,
                          std::size_t first, std::size_t last, std::string_view font_directory,
                          FrameResources& resources, const PixelRect& target,
                          std::size_t remaining_bytes, std::string* error) {
    for (std::size_t index = first; index < last; ++index) {
        const auto& command = commands[index];
        if (!is_effect_layer(command)) {
            if (!paint_command(canvas, command, font_directory, resources, error)) return false;
            continue;
        }

        const auto end = layer_end(commands, index);
        const float reach = std::ceil(effect_chain_cost(command.effects).total.radius *
                                      resources.scale);
        const auto pad = static_cast<int>(std::min(reach, 1'000'000.0F)) + kExtentMargin;
        const PixelRect input{target.left - pad, target.top - pad,
                              target.right + pad, target.bottom + pad};
        const auto painted = effect_paint_extent(command, resources.scale);
        const auto extent = painted ? intersection(*painted, input) : input;
        LayerImage layer;
        if (!extent.empty()) {
            const auto info = canvas.imageInfo().makeWH(static_cast<int>(extent.width()),
                                                        static_cast<int>(extent.height()));
            const auto bytes = info.computeMinByteSize();
            if (bytes > remaining_bytes) {
                set_error(error, "Skia raster effect layers exceed the pixel budget");
                return false;
            }
            SkSurfaceProps props;
            canvas.getProps(&props);
            auto surface = SkSurfaces::Raster(info, &props);
            if (!surface) {
                set_error(error, "Could not allocate a Skia raster effect layer");
                return false;
            }
            auto& offscreen = *surface->getCanvas();
            offscreen.clear(SkColors::kTransparent);
            offscreen.translate(static_cast<float>(-extent.left), static_cast<float>(-extent.top));
            offscreen.scale(resources.scale, resources.scale);
            if (!paint_raster_members(offscreen, commands, index + 1U, end - 1U, font_directory,
                                      resources, extent, remaining_bytes - bytes, error)) {
                return false;
            }
            layer = {surface->makeImageSnapshot(), extent};
            if (!layer.image) {
                set_error(error, "Could not snapshot a Skia raster effect layer");
                return false;
            }
        }
        composite_effects(canvas, command, layer.image ? &layer : nullptr, resources.scale,
                          resources);
        index = end - 1U;
    }
    return true;
}

// A planned layer for one frame, resolved against its image.
struct ActiveLayer final {
    std::size_t begin = 0;
    std::size_t end = 0;
    float opacity = 1.0F;
    BlendMode blend_mode = BlendMode::normal;
    const LayerImage* image = nullptr;
    /// The layer's `begin_layer` when it carries effects.
    const PaintCommand* effects = nullptr;
    /// The device pixels the composite can paint.
    PixelRect area{};
};

void composite_layer(SkCanvas& canvas, const ActiveLayer& layer, float scale,
                     FrameResources& resources) {
    if (layer.effects != nullptr) {
        composite_effects(canvas, *layer.effects, layer.image, scale, resources);
        return;
    }
    const int saved = canvas.save();
    canvas.resetMatrix();
    SkPaint paint;
    paint.setAlphaf(std::clamp(layer.opacity, 0.0F, 1.0F));
    paint.setBlendMode(sk_blend_mode(layer.blend_mode));
    canvas.drawImage(layer.image->image, static_cast<float>(layer.image->extent.left),
                     static_cast<float>(layer.image->extent.top), SkSamplingOptions(), &paint);
    canvas.restoreToCount(saved);
}

}  // namespace

std::string_view to_string(FullRepaintReason reason) noexcept {
    switch (reason) {
        case FullRepaintReason::none: return "none";
        case FullRepaintReason::full_render: return "full_render";
        case FullRepaintReason::first_frame: return "first_frame";
        case FullRepaintReason::surface_recreated: return "surface_recreated";
        case FullRepaintReason::previous_frame_failed: return "previous_frame_failed";
        case FullRepaintReason::scene_version: return "scene_version";
        case FullRepaintReason::frame_changed: return "frame_changed";
        case FullRepaintReason::reload: return "reload";
        case FullRepaintReason::full_damage: return "full_damage";
        case FullRepaintReason::damage_threshold: return "damage_threshold";
        case FullRepaintReason::frame_mismatch: return "frame_mismatch";
        case FullRepaintReason::damage_model_version: return "damage_model_version";
        case FullRepaintReason::damage_frame_mismatch: return "damage_frame_mismatch";
        case FullRepaintReason::device_recovered: return "device_recovered";
    }
    return "unknown";
}

namespace detail {

bool paint_skia_raster_scene(SkCanvas& canvas, const Scene& scene,
                             const SkiaRasterOptions& options, std::string* error) {
    auto commands = make_paint_commands(scene);
    unbound_plot_layers(commands, options.scale);
    const auto info = canvas.imageInfo();
    const PixelRect target{0, 0, info.width(), info.height()};
    FrameResources resources{.scale = options.scale};
    canvas.clear(sk_color(scene.background));
    canvas.scale(options.scale, options.scale);
    return paint_raster_members(canvas, commands, 0, commands.size(), options.font_directory,
                                resources, target, kRasterByteBudget - info.computeMinByteSize(),
                                error);
}


// The Dawn instance and the current device of a `SkiaDawnDevice`, or of a
// surface that owns its device. Everything but `LossState` belongs to the
// render thread; the device-lost callback only publishes into `LossState`.
class DawnDeviceCore final {
public:
    DawnDeviceCore() = default;
    DawnDeviceCore(const DawnDeviceCore&) = delete;
    DawnDeviceCore& operator=(const DawnDeviceCore&) = delete;

    ~DawnDeviceCore() {
        queue_ = nullptr;
        device_ = nullptr;
        adapter_ = nullptr;
        compatible_surface_ = nullptr;
        instance_ = nullptr;
        native_instance_.reset();
    }

    bool create_instance(std::string* error) {
        if (!dawn_bootstrap_is_registered(error)) return false;
        wgpu::InstanceDescriptor instance_descriptor{};
        const wgpu::InstanceFeatureName instance_features[] = {
            wgpu::InstanceFeatureName::TimedWaitAny,
        };
        instance_descriptor.requiredFeatureCount = 1;
        instance_descriptor.requiredFeatures = instance_features;
        native_instance_ = std::make_unique<dawn::native::Instance>(
            reinterpret_cast<const WGPUInstanceDescriptor*>(&instance_descriptor));
        instance_ = wgpu::Instance(native_instance_->Get());
        if (!instance_) {
            set_error(error, "Dawn could not create an instance");
            return false;
        }
        return true;
    }

    // The surface every adapter this core requests must present to.
    void set_compatible_surface(wgpu::Surface surface) {
        compatible_surface_ = std::move(surface);
    }

    // Requests an adapter and a device from the instance and makes them
    // current under the next generation. The current device is kept when
    // either request fails.
    bool acquire(std::string* error, const wgpu::Surface& compatible = {}) {
        const auto current = generation_.load(std::memory_order_relaxed);
        if (current > 0 && take_injection(failing_recreations)) {
            set_error(error, "device recreation failed by test injection");
            return false;
        }
        wgpu::RequestAdapterOptions adapter_options{};
        adapter_options.powerPreference = wgpu::PowerPreference::HighPerformance;
        adapter_options.backendType = platform_backend();
        if (compatible) {
            adapter_options.compatibleSurface = compatible;
        } else if (compatible_surface_) {
            adapter_options.compatibleSurface = compatible_surface_;
        }
        wgpu::Adapter adapter;
        wgpu::RequestAdapterStatus adapter_status = wgpu::RequestAdapterStatus::Unavailable;
        std::string adapter_message;
        instance_.RequestAdapter(
            &adapter_options,
            wgpu::CallbackMode::AllowProcessEvents,
            [&](wgpu::RequestAdapterStatus status, wgpu::Adapter result,
                wgpu::StringView message) {
                adapter_status = status;
                adapter_message = string_view(message);
                if (status == wgpu::RequestAdapterStatus::Success) {
                    adapter = std::move(result);
                }
            });
        instance_.ProcessEvents();
        if (adapter_status != wgpu::RequestAdapterStatus::Success || !adapter) {
            set_error(error, "Dawn " + std::string(platform_backend_name()) +
                      " adapter unavailable: " + adapter_message);
            return false;
        }
        if (take_injection(failing_device_requests)) {
            set_error(error, "Dawn " + std::string(platform_backend_name()) +
                      " device unavailable: failed by test injection");
            return false;
        }

        const auto generation = current + 1U;
        wgpu::DeviceDescriptor device_descriptor{};
        device_descriptor.label = "Vellum Skia/Dawn Device";
        const wgpu::FeatureName timestamp_feature[] = {wgpu::FeatureName::TimestampQuery};
        wgpu::AdapterInfo timing_info{};
        adapter.GetInfo(&timing_info);
        PROBE("adapter type=%d backend=%d device='%s' desc='%s' timestamp_available=%d",
              static_cast<int>(timing_info.adapterType), static_cast<int>(timing_info.backendType),
              string_view(timing_info.device).c_str(), string_view(timing_info.description).c_str(),
              static_cast<int>(static_cast<bool>(adapter.HasFeature(wgpu::FeatureName::TimestampQuery))));
        // Skia times a frame with WriteTimestamp on every backend but Metal, and
        // Dawn rejects that call, and the whole command buffer with it, unless
        // the device allows unsafe APIs. Asking for the feature there would blank
        // every frame, so GPU time is reported on Metal only.
        if ((platform_backend() == wgpu::BackendType::Metal || probe_env("VELLUM_PROBE_TIMESTAMP")) &&
            adapter.HasFeature(wgpu::FeatureName::TimestampQuery)) {
            device_descriptor.requiredFeatureCount = 1;
            device_descriptor.requiredFeatures = timestamp_feature;
        }
#if SK_MILESTONE >= 160
        auto oom = std::make_shared<std::atomic<std::uint64_t>>(0);
        // Dawn retires the uncaptured-error callback before releasing the loss closure.
        device_descriptor.SetUncapturedErrorCallback(
            [](const wgpu::Device&, wgpu::ErrorType type, wgpu::StringView message,
               std::atomic<std::uint64_t>* epoch) {
                if (type == wgpu::ErrorType::OutOfMemory) {
                    epoch->fetch_add(1, std::memory_order_relaxed);
                    return;
                }
                report_uncaptured_error(type, message);
            }, oom.get());
#else
        device_descriptor.SetUncapturedErrorCallback(
            [](const wgpu::Device&, wgpu::ErrorType type, wgpu::StringView message) {
                report_uncaptured_error(type, message);
            });
#endif
        device_descriptor.SetDeviceLostCallback(
            wgpu::CallbackMode::AllowSpontaneous,
            [state = loss_, generation
#if SK_MILESTONE >= 160
             , oom
#endif
            ](const wgpu::Device&, wgpu::DeviceLostReason reason, wgpu::StringView message) {
#if SK_MILESTONE >= 160
                // Dawn retires the error callback before delivering device loss.
                (void)oom;
#endif
                if (reason == wgpu::DeviceLostReason::Destroyed ||
                    reason == wgpu::DeviceLostReason::CallbackCancelled ||
                    reason == wgpu::DeviceLostReason::FailedCreation) {
                    return;
                }
                state->publish(generation, string_view(message));
            });
        // Activated before the request, so a loss reported before the device
        // is installed is kept rather than dropped as a stale generation.
        loss_->activate(generation);
        wgpu::Device device;
        wgpu::RequestDeviceStatus device_status = wgpu::RequestDeviceStatus::Error;
        std::string device_message;
        adapter.RequestDevice(
            &device_descriptor,
            wgpu::CallbackMode::AllowProcessEvents,
            [&](wgpu::RequestDeviceStatus status, wgpu::Device result,
                wgpu::StringView message) {
                device_status = status;
                device_message = string_view(message);
                if (status == wgpu::RequestDeviceStatus::Success) {
                    device = std::move(result);
                }
            });
        instance_.ProcessEvents();
        if (device_status != wgpu::RequestDeviceStatus::Success || !device) {
            loss_->activate(current);
            set_error(error, "Dawn " + std::string(platform_backend_name()) +
                      " device unavailable: " + device_message);
            return false;
        }
        if (current > 0 && take_injection(losing_recreations)) {
            device.ForceLoss(wgpu::DeviceLostReason::Unknown, "Vellum simulated device loss");
            instance_.ProcessEvents();
        }
        adapter_ = std::move(adapter);
        device_ = std::move(device);
        queue_ = device_.GetQueue();
#if SK_MILESTONE >= 160
        oom_ = std::move(oom);
#endif
        generation_.store(generation, std::memory_order_relaxed);
        return true;
    }

    const wgpu::Instance& instance() const noexcept { return instance_; }
    const wgpu::Adapter& adapter() const noexcept { return adapter_; }
    const wgpu::Device& device() const noexcept { return device_; }
    const wgpu::Queue& queue() const noexcept { return queue_; }
    std::uint64_t generation() const noexcept {
        return generation_.load(std::memory_order_relaxed);
    }

#if SK_MILESTONE >= 160
    std::uint64_t oom_epoch() const noexcept {
        return oom_ ? oom_->load(std::memory_order_relaxed) : 0;
    }
#endif

    // Whether the current device has been lost.
    bool current_lost() const noexcept {
        const auto current = generation();
        return current > 0 && loss_->lost.load(std::memory_order_acquire) == current;
    }

    // Records that the device of `generation` is lost, as the callback does,
    // for a loss the render thread found first (Graphite reporting it).
    void report_lost(std::uint64_t generation, std::string_view message) {
        loss_->publish(generation, message);
    }

    // Counts and reports the loss of `generation` once, however many surfaces
    // see it.
    void note_loss(std::uint64_t generation) {
        if (generation <= reported_loss_) return;
        reported_loss_ = generation;
        losses_.fetch_add(1U, std::memory_order_relaxed);
        const auto message = loss_->message_for(generation);
        gpu_runtime::emit_gpu_diagnostic(
            gpu_runtime::GpuDiagnosticSeverity::error, "vellum.graphics.device_lost",
            message.empty() ? std::string_view("the Dawn device was lost")
                            : std::string_view(message));
    }


    // Makes the current device usable: does nothing while it is live, and
    // otherwise creates its replacement, at most once per call and no sooner
    // than the backoff since the previous attempt allows. The replacement's
    // adapter must present to `compatible` when it is given.
    bool recover(std::string* error, const wgpu::Surface& compatible = {}) {
        if (!current_lost()) return true;
        if (terminal_.load(std::memory_order_acquire)) {
            set_error(error, "the Dawn device was lost and could not be recreated after " +
                                 std::to_string(testing::kDeviceRecoveryAttempts) +
                                 " attempts");
            return false;
        }
        const auto owner = render_thread_.load(std::memory_order_relaxed);
        if (owner != std::thread::id{} && owner != std::this_thread::get_id()) {
            set_error(error,
                      "the Dawn device was lost; only its render thread may recreate it");
            return false;
        }
        const auto now = recovery_now();
        if (attempts_in_row_ > 0 && now < next_attempt_) {
            const auto wait = std::chrono::duration_cast<std::chrono::milliseconds>(
                next_attempt_ - now);
            set_error(error, "the Dawn device was lost; the next recreation attempt is in " +
                                 std::to_string(wait.count()) + " ms");
            return false;
        }
        // A replacement no surface has drawn on counts against the limit too,
        // so devices that keep failing after creation end recovery as well.
        if (attempts_in_row_ >= testing::kDeviceRecoveryAttempts) {
            return give_up(error, "no replacement device drew a frame");
        }
        ++attempts_in_row_;
        std::string reason;
        bool created = acquire(&reason, compatible);
        if (created && current_lost()) {
            note_loss(generation());
            created = false;
            reason = "the new device was lost as soon as it was created";
        }
        if (created) {
            recreations_.fetch_add(1U, std::memory_order_relaxed);
            next_attempt_ = now + recovery_backoff(attempts_in_row_);
            gpu_runtime::emit_gpu_diagnostic(
                gpu_runtime::GpuDiagnosticSeverity::info, "vellum.graphics.device_recovered",
                "a new Dawn device replaced the lost one");
            return true;
        }
        failed_attempts_.fetch_add(1U, std::memory_order_relaxed);
        if (attempts_in_row_ >= testing::kDeviceRecoveryAttempts) {
            return give_up(error, reason);
        }
        next_attempt_ = now + recovery_backoff(attempts_in_row_);
        const auto message = "the Dawn device was lost and recreating it failed: " + reason;
        gpu_runtime::emit_gpu_diagnostic(gpu_runtime::GpuDiagnosticSeverity::warning,
                                         "vellum.graphics.device_recovery", message);
        set_error(error, message);
        return false;
    }

    // A surface drew a frame on the device of `generation` from this thread,
    // the render thread from now on. A frame on the current device also
    // starts a new run of recreation attempts for its next loss.
    void note_frame(std::uint64_t generation) noexcept {
        render_thread_.store(std::this_thread::get_id(), std::memory_order_relaxed);
        if (generation == this->generation() && !current_lost()) attempts_in_row_ = 0;
    }

    void force_loss() {
        if (!device_ || current_lost()) return;
        device_.ForceLoss(wgpu::DeviceLostReason::Unknown, "Vellum simulated device loss");
        instance_.ProcessEvents();
    }

    DeviceRecoveryStats stats() const {
        return {
            .generation = generation(),
            .losses = losses_.load(std::memory_order_relaxed),
            .recreations = recreations_.load(std::memory_order_relaxed),
            .failed_attempts = failed_attempts_.load(std::memory_order_relaxed),
            .terminal = terminal_.load(std::memory_order_acquire),
        };
    }

private:
    bool give_up(std::string* error, const std::string& reason) {
        terminal_.store(true, std::memory_order_release);
        const auto message = "the Dawn device was lost and could not be recreated after " +
                             std::to_string(attempts_in_row_) + " attempts: " + reason;
        gpu_runtime::emit_gpu_diagnostic(gpu_runtime::GpuDiagnosticSeverity::fatal,
                                         "vellum.graphics.device_recovery", message);
        set_error(error, message);
        return false;
    }

    // Shared with the device-lost callbacks, which can outlive the core and
    // run on any thread.
    struct LossState final {
        std::atomic<std::uint64_t> lost{0};
        std::mutex mutex;
        std::uint64_t active = 0;
        std::uint64_t message_generation = 0;
        std::string message;

        void activate(std::uint64_t generation) {
            std::lock_guard lock(mutex);
            active = generation;
        }

        void publish(std::uint64_t generation, std::string_view text) {
            std::lock_guard lock(mutex);
            if (generation != active || lost.load(std::memory_order_relaxed) >= generation) {
                return;
            }
            message_generation = generation;
            message.assign(text.substr(0, 256));
            lost.store(generation, std::memory_order_release);
        }

        std::string message_for(std::uint64_t generation) {
            std::lock_guard lock(mutex);
            return message_generation == generation ? message : std::string{};
        }
    };

    std::unique_ptr<dawn::native::Instance> native_instance_;
    wgpu::Instance instance_;
    wgpu::Surface compatible_surface_;
    wgpu::Adapter adapter_;
    wgpu::Device device_;
    wgpu::Queue queue_;
    std::atomic<std::uint64_t> generation_{0};
    std::shared_ptr<LossState> loss_ = std::make_shared<LossState>();
#if SK_MILESTONE >= 160
    std::shared_ptr<std::atomic<std::uint64_t>> oom_;
#endif
    std::uint64_t reported_loss_ = 0;
    std::atomic<std::thread::id> render_thread_{};
    std::uint32_t attempts_in_row_ = 0;
    std::chrono::steady_clock::time_point next_attempt_{};
    std::atomic<std::uint64_t> losses_{0};
    std::atomic<std::uint64_t> recreations_{0};
    std::atomic<std::uint64_t> failed_attempts_{0};
    std::atomic<bool> terminal_{false};
};

}  // namespace detail

class SkiaDawnSurface::Impl final {
public:
    ~Impl() {
        detail::flush_frame_trace_from_environment();
        layer_images_.clear();
        frame_surface_.reset();
        retained_image_.reset();
        retained_surface_.reset();
        recorder_.reset();
        if (context_ && !stale()) {
            submit_graphite(skgpu::graphite::SyncToCpu::kYes);
            context_->checkAsyncWorkCompletion();
        }
        context_.reset();
        current_texture_ = nullptr;
        surface_ = nullptr;
        queue_ = nullptr;
        device_ = nullptr;
        adapter_ = nullptr;
        core_.reset();
    }

    bool initialize(const Config& requested, std::shared_ptr<detail::DawnDeviceCore> core,
                    std::string* error) {
        config_ = requested;
        detail::start_frame_trace_from_environment();
        damage_overlay_ = config_.damage_overlay || environment_flag_on("VELLUM_DAMAGE_OVERLAY");
        if (config_.width == 0 || config_.height == 0 ||
            !std::isfinite(config_.scale) || config_.scale <= 0.0F) {
            set_error(error, "GPU surface dimensions and scale must be positive");
            return false;
        }

        const bool owns_device = core == nullptr;
        if (owns_device) {
            core = std::make_shared<detail::DawnDeviceCore>();
            if (!core->create_instance(error)) return false;
        }
        core_ = std::move(core);

        if (config_.native_surface_handle != nullptr) {
            wgpu::SurfaceDescriptor descriptor{};
#if defined(__APPLE__)
            wgpu::SurfaceSourceMetalLayer source{};
            source.layer = config_.native_surface_handle;
            descriptor.nextInChain = &source;
#elif defined(_WIN32)
            wgpu::SurfaceSourceWindowsHWND source{};
            source.hwnd = config_.native_surface_handle;
            descriptor.nextInChain = &source;
#elif defined(__ANDROID__)
            wgpu::SurfaceSourceAndroidNativeWindow source{};
            source.window = config_.native_surface_handle;
            descriptor.nextInChain = &source;
#elif defined(__linux__)
            const auto* x11 = static_cast<const Config::X11NativeHandle*>(
                config_.native_surface_handle);
            if (x11 == nullptr || x11->display == nullptr || x11->window == 0) {
                set_error(error, "Linux native surface needs an X11 display and window");
                return false;
            }
            wgpu::SurfaceSourceXlibWindow source{};
            source.display = x11->display;
            source.window = static_cast<std::uint64_t>(x11->window);
            descriptor.nextInChain = &source;
#else
            set_error(error, "native GPU surfaces are unavailable on this platform");
            return false;
#endif
            surface_ = core_->instance().CreateSurface(&descriptor);
            if (!surface_) {
                set_error(error, "Dawn could not create the native GPU surface");
                return false;
            }
        }

        if (owns_device) {
            core_->set_compatible_surface(surface_);
            if (!core_->acquire(error)) return false;
        } else if (!core_->recover(error)) {
            return false;
        }
        if (!build_on_device(error)) return false;
        retained_reason_ = FullRepaintReason::first_frame;
        return true;
    }

    // Creates the Graphite context and recorder, configures the native
    // surface and allocates the retained surface on the core's current device.
    bool build_on_device(std::string* error) {
        adapter_ = core_->adapter();
        device_ = core_->device();
        queue_ = core_->queue();
        generation_ = core_->generation();
        if (device_losses_ > 0 && take_injection(failing_rebuilds)) {
            set_error(error, "the surface rebuild failed by test injection");
            return false;
        }

        skgpu::graphite::DawnBackendContext backend_context;
        backend_context.fInstance = core_->instance();
        backend_context.fDevice = device_;
        backend_context.fQueue = queue_;
        skgpu::graphite::ContextOptions context_options;
        context_options.fInternalMultisampleCount =
            skgpu::graphite::ToSampleCount(internal_samples.load());
#if SK_MILESTONE >= 160
        pressure_.policy = {};
        pressure_.reserve_budget();
        context_options.fGpuBudgetInBytes = pressure_.context_budget();
#endif
        context_ = skgpu::graphite::ContextFactory::MakeDawn(
            backend_context, context_options);
        if (!context_) {
            set_error(error, "Skia Graphite could not use the Dawn device");
            return false;
        }
        if (!create_recorder(error)) return false;

#if SK_MILESTONE >= 160
        dawn_oom_seen_ = 0;
        purge_pending_ = false;
#endif
        if (surface_ && !configure_surface(error)) {
            return false;
        }
        if (!create_retained(error)) {
            return false;
        }
        note_configured();
        gpu_stats_supported_ = static_cast<bool>(
            context_->supportedGpuStats() & skgpu::GpuStatsFlags::kElapsedTime);
        PROBE("device timestamp=%d gpu_stats_supported=%d",
              static_cast<int>(static_cast<bool>(device_.HasFeature(wgpu::FeatureName::TimestampQuery))),
              static_cast<int>(gpu_stats_supported_));
        if (probe_env("VELLUM_PROBE_NO_STATS")) gpu_stats_supported_ = false;

        wgpu::AdapterInfo adapter_info{};
        adapter_.GetInfo(&adapter_info);
        evidence_.available = true;
        evidence_.native_surface = surface_ != nullptr;
        evidence_.fallback = false;
        evidence_.renderer = "Skia Graphite";
        evidence_.backend = backend_name(adapter_info.backendType);
        evidence_.adapter = string_view(adapter_info.device);
        if (evidence_.adapter.empty()) {
            evidence_.adapter = "Dawn " + evidence_.backend + " adapter";
        }
        evidence_.texture_format = "bgra8unorm";
        if (evidence_.backend != platform_backend_name()) {
            set_error(error, "requested " + std::string(platform_backend_name()) +
                      " backend but Dawn selected " + evidence_.backend);
            return false;
        }
        return true;
    }

    bool resize(std::uint32_t width, std::uint32_t height, float scale,
                std::string* error) {
        if (width == 0 || height == 0 || !std::isfinite(scale) || scale <= 0.0F) {
            set_error(error, "GPU surface dimensions and scale must be positive");
            return false;
        }
        const bool rescaled = std::memcmp(&config_.scale, &scale, sizeof(float)) != 0;
        config_.width = width;
        config_.height = height;
        config_.scale = scale;
        drop_all_layers(rescaled ? LayerInvalidation::scale : LayerInvalidation::resize);
        frame_surface_.reset();
        retained_valid_ = false;
        retained_reason_ = FullRepaintReason::surface_recreated;
        if (!ensure_device(nullptr, false)) return true;
        if (surface_ && !configure_surface(error)) {
            return false;
        }
        if (!create_retained(error)) return false;
        note_configured();
        trim_when_settled_ = true;
        trim_since_frame_ = caches_.frame + 1U;
        return true;
    }

    // The scene each render path draws: `authored` with its tracks evaluated
    // at its clock, held in `storage` when it has any.
    static const Scene& drawn_scene(const Scene& authored, std::optional<Scene>& storage) {
        if (!scene_has_tracks(authored)) return authored;
        return storage.emplace(evaluate_tracks(authored));
    }

    bool render(const Scene& authored, std::string* error) {
        if (!accepts_with_diagnostics(authored, error)) return false;
        if (!ensure_device(error, true)) return false;
        std::optional<Scene> storage;
        const Scene& scene = drawn_scene(authored, storage);
        discard_tracked_damage(scene);
        return draw_frame(scene, FullRepaintReason::full_render, nullptr, error);
    }

    bool render_incremental(const Scene& authored, std::string* error) {
        if (!accepts_with_diagnostics(authored, error)) return false;
        if (!ensure_device(error, true)) return false;
        std::optional<Scene> storage;
        const Scene& scene = drawn_scene(authored, storage);
        tracker_.commit(testing::animation_rules().evaluate_for_damage ? scene : authored,
                        config_.scale);
        const auto damage = tracker_.take_damage();
        return draw_frame(scene, FullRepaintReason::none, &damage, error);
    }

    bool render(const Scene& authored, const DamageRegion& damage, std::string* error) {
        if (!accepts_with_diagnostics(authored, error)) return false;
        if (!ensure_device(error, true)) return false;
        std::optional<Scene> storage;
        const Scene& scene = drawn_scene(authored, storage);
        const auto invalidated = tracker_.take_damage();
        discard_tracked_damage(scene);
        const auto frame = frame_rect(scene, config_.scale);
        const bool unframed_nothing = damage.frame().empty() && damage.empty();
        if (!unframed_nothing && damage.frame() != frame) {
            return draw_frame(scene, FullRepaintReason::damage_frame_mismatch, nullptr, error);
        }
        DamageRegion merged(frame, damage.frame().empty() ? DamagePolicy{} : damage.policy());
        merged.add(damage);
        merged.add(invalidated);
        return draw_frame(scene, FullRepaintReason::none, &merged, error);
    }

    void set_damage_model_version(std::uint32_t version) noexcept {
        damage_model_version_ = version;
    }

    void set_damage_overlay(bool enabled) noexcept {
        damage_overlay_ = enabled;
        if (!enabled) overlay_rects_.clear();
    }

    bool damage_overlay() const noexcept { return damage_overlay_; }

    std::vector<PixelRect> test_overlay_rects() const { return overlay_rects_; }

    std::uint64_t test_overlay_presented() const noexcept { return overlay_presented_; }

    bool test_serves_partial_redraw(std::uint32_t version) const noexcept {
        return serves_partial_redraw(version);
    }

    void simulate_device_loss() {
        if (device_ && generation_ == core_->generation()) core_->force_loss();
    }

    void invalidate(InvalidationReason reason, std::string_view node_id) {
        if (reason == InvalidationReason::reload) {
            reload_pending_ = true;
            drop_all_layers(LayerInvalidation::reload);
        } else if (!node_id.empty()) {
            layer_cache_.invalidate_node(node_id);
            release_dropped_layers();
        }
        tracker_.invalidate(reason, node_id);
    }

    void set_layer_cache_policy(const LayerCachePolicy& policy) {
        layer_cache_.set_policy(policy);
        release_dropped_layers();
    }

    LayerCacheStats layer_cache_stats() const { return layer_cache_.stats(); }

    FrameStats frame_stats() const {
        FrameStats stats = stats_;
        stats.device_losses = device_losses_;
        stats.device_recoveries = device_recoveries_;
        if (gpu_timer_ && gpu_timer_->frame == stats.frame && gpu_timer_->available) {
            stats.gpu_time_available = true;
            stats.gpu_milliseconds = static_cast<double>(gpu_timer_->nanoseconds) / 1.0e6;
        }
        return stats;
    }

    void set_cache_budgets(const RenderCacheBudgets& budgets) {
        if (caches_.set_budgets(budgets) > 0U) note_trim(CacheTrimReason::budget_changed);
    }

    RenderCacheBudgets cache_budgets() const { return caches_.budgets(); }

    const std::vector<LoweringDiagnostic>& diagnostics() const noexcept { return diagnostics_; }

    RenderTelemetry telemetry() const {
        const auto frame = frame_stats();
        RenderTelemetry telemetry;
        telemetry.frame = frame.frame;
        telemetry.full_repaint = frame.full_repaint;
        telemetry.full_repaint_reason = std::string(to_string(frame.full_repaint_reason));
        telemetry.damage_area_pixels = frame.damage_area_pixels;
        telemetry.frame_area_pixels = frame.frame_area_pixels;
        telemetry.damage_fraction = frame.damage_fraction;
        telemetry.paint_commands_total = frame.paint_commands_total;
        telemetry.paint_commands_recorded = frame.paint_commands_recorded;
        telemetry.layer_count = layer_count_;
        telemetry.paragraphs = caches_.paragraphs.stats();
        telemetry.gradients = caches_.gradients.stats();
        telemetry.textures = caches_.textures.stats();
        telemetry.atlas_bytes = telemetry.textures.bytes;
        telemetry.gpu_time_available = frame.gpu_time_available;
        telemetry.gpu_milliseconds = frame.gpu_milliseconds;
        telemetry.cpu_milliseconds = frame.cpu_milliseconds;
        telemetry.resize_settled = resize_state_.settled();
        telemetry.trims = trims_;
        telemetry.last_trim = last_trim_;
        telemetry.device_losses = frame.device_losses;
        telemetry.device_recoveries = frame.device_recoveries;
        return telemetry;
    }

    bool finish(std::string* error) {
        if (!ensure_device(error, false)) return false;
        if (!submit_graphite(skgpu::graphite::SyncToCpu::kYes, error)) return false;
        context_->checkAsyncWorkCompletion();
        core_->instance().ProcessEvents();
        trace_gpu_time();
        return ensure_device(error, false);
    }

    // Records what the frame loses through `accept_scene`, the decision every
    // backend shares.
    bool accepts_with_diagnostics(const Scene& scene, std::string* error) {
        auto acceptance = accept_scene(scene);
        diagnostics_ = std::move(acceptance.diagnostics);
        if (acceptance.accepted) {
            for (auto& wide : plot_extent_diagnostics(scene, config_.scale)) {
                diagnostics_.push_back(std::move(wide));
            }
            for (auto& missing : missing_glyph_diagnostics(scene, config_.font_directory)) {
                diagnostics_.push_back(std::move(missing));
            }
            return true;
        }
        set_error(error, std::move(acceptance.reason));
        return false;
    }

    bool capture_png(std::vector<std::uint8_t>& png, std::string* error) {
        std::vector<std::uint8_t> rgba;
        std::uint32_t pixel_width = 0;
        std::uint32_t pixel_height = 0;
        if (!capture_rgba(rgba, pixel_width, pixel_height, error)) {
            return false;
        }
        const auto image_info = SkImageInfo::Make(
            static_cast<int>(pixel_width), static_cast<int>(pixel_height),
            kRGBA_8888_SkColorType,
            kPremul_SkAlphaType, SkColorSpace::MakeSRGB());
        const SkPixmap pixmap(image_info, rgba.data(),
                             static_cast<std::size_t>(pixel_width) * 4U);
        SkDynamicMemoryWStream stream;
        SkPngEncoder::Options options;
        if (!SkPngEncoder::Encode(&stream, pixmap, options)) {
            set_error(error, "Skia could not encode the captured frame as PNG");
            return false;
        }
        auto data = stream.detachAsData();
        if (!data || data->isEmpty()) {
            set_error(error, "Skia returned an empty PNG capture");
            return false;
        }
        const auto* begin = static_cast<const std::uint8_t*>(data->data());
        png.assign(begin, begin + data->size());
        return true;
    }

    bool capture_rgba(std::vector<std::uint8_t>& rgba,
                      std::uint32_t& pixel_width,
                      std::uint32_t& pixel_height,
                      std::string* error) {
        if (!last_scene_.has_value()) {
            set_error(error, "capture requires one successfully submitted scene");
            return false;
        }
        if (!ensure_device(error, false)) return false;
        if (!retained_valid_) {
            const Scene scene = *last_scene_;
            const auto saved = stats_;
            const auto saved_layers = layer_count_;
            const auto saved_caches = caches_.frame_state();
            const bool reload = reload_pending_;
            internal_redraw_ = true;
            const bool redrawn = draw_frame(scene, FullRepaintReason::full_render, nullptr, error,
                                            /*count_frame=*/false);
            internal_redraw_ = false;
            stats_ = saved;
            layer_count_ = saved_layers;
            caches_.restore(saved_caches);
            reload_pending_ = reload;
            if (!redrawn) return false;
            tracker_.commit(scene, config_.scale);
        }
        if (!read_frame(rgba, error)) {
            return false;
        }
        pixel_width = static_cast<std::uint32_t>(physical_width());
        pixel_height = static_cast<std::uint32_t>(physical_height());
        return true;
    }

    const GpuEvidence& evidence() const noexcept { return evidence_; }

    // Renders each stage of the effect group of `node_id` on its own
    // target-sized surface and reads it back: the scene before the group,
    // the group's members, each prefix of its filter chain, its backdrop over
    // the scene before it, and the composited result.
    bool capture_effect_passes(const Scene& scene, std::string_view node_id,
                               std::vector<EffectPassCapture>& passes, std::string* error) {
        passes.clear();
        if (!ensure_device(error, false)) return false;
        if (!context_ || !recorder_ || !retained_surface_) {
            set_error(error, "Skia/Dawn surface is not initialized");
            return false;
        }
        if (!accepts_with_diagnostics(scene, error)) return false;
        std::vector<PaintCommandRange> ranges;
        auto commands = make_paint_commands(scene, &ranges);
        unbound_plot_layers(commands, config_.scale);
        std::size_t begin = commands.size();
        for (std::size_t index = 0; index < commands.size(); ++index) {
            if (is_effect_layer(commands[index]) && commands[index].node_id == node_id) {
                begin = index;
                break;
            }
        }
        if (begin == commands.size()) {
            set_error(error, "the scene has no effect group for " + std::string(node_id));
            return false;
        }
        const auto end = layer_end(commands, begin);
        std::vector<ParagraphSlot> paragraphs(commands.size());
        const auto saved_caches = caches_.frame_state();
        caches_.begin_frame();
        struct Restore final {
            detail::SkiaResourceCaches& caches;
            detail::SkiaResourceCaches::FrameState state;
            ~Restore() { caches.restore(state); }
        } restore{caches_, saved_caches};
        FrameResources resources{.meshes = {.recorder = recorder_.get()}, .caches = &caches_};
        const auto extent = layer_extent(commands, begin + 1U, end - 1U, paragraphs,
                                         effect_input_rect(commands[begin]));
        if (!extent) {
            set_error(error, "the effect group's extent cannot be measured");
            return false;
        }
        LayerImage image;
        if (!record_effect_content(commands, begin, end, *extent, paragraphs, resources, error,
                                   nullptr, nullptr, image)) {
            return false;
        }
        const auto& layer = commands[begin];
        const auto read = [&](std::string name, const std::function<bool(SkCanvas&)>& draw) {
            auto surface = SkSurfaces::RenderTarget(
                recorder_.get(), retained_info(physical_width(), physical_height()));
            if (!surface) {
                set_error(error, "Skia Graphite could not allocate a pass capture");
                return false;
            }
            auto* canvas = surface->getCanvas();
            canvas->clear(SkColors::kTransparent);
            canvas->scale(config_.scale, config_.scale);
            const int saved = canvas->save();
            if (!draw(*canvas)) return false;
            canvas->restoreToCount(saved);
            EffectPassCapture pass{.name = std::move(name)};
            if (!read_offscreen(*surface, pass.rgba, error)) return false;
            pass.width = static_cast<std::uint32_t>(physical_width());
            pass.height = static_cast<std::uint32_t>(physical_height());
            passes.push_back(std::move(pass));
            return true;
        };
        const auto behind = [&](SkCanvas& canvas) {
            const int saved = canvas.save();
            canvas.resetMatrix();
            canvas.clear(sk_color(scene.background));
            canvas.restoreToCount(saved);
            const int open = canvas.save();
            const bool ok = paint_members(canvas, commands, 0, begin, paragraphs, resources, error,
                                          nullptr, nullptr);
            canvas.restoreToCount(open);
            return ok;
        };
        const LayerImage* content = image.image ? &image : nullptr;
        if (!read("behind", behind)) return false;
        if (!read("content", [&](SkCanvas& canvas) {
                composite_effects(canvas, layer, content, config_.scale, resources,
                                  {.backdrop = false, .filters = 0});
                return true;
            })) {
            return false;
        }
        std::size_t filters = 0;
        for (const auto& effect : layer.effects) {
            if (!is_filter_effect(effect)) continue;
            ++filters;
            const char* kind = effect.kind == EffectKind::blur           ? "blur"
                               : effect.kind == EffectKind::color_matrix ? "color_matrix"
                                                                         : "drop_shadow";
            if (!read("filter " + std::to_string(filters) + " " + kind, [&](SkCanvas& canvas) {
                    composite_effects(canvas, layer, content, config_.scale, resources,
                                      {.backdrop = false, .filters = filters});
                    return true;
                })) {
                return false;
            }
        }
        if (backdrop_paint(layer.effects, config_.scale).present &&
            !read("backdrop", [&](SkCanvas& canvas) {
                if (!behind(canvas)) return false;
                composite_effects(canvas, layer, content, config_.scale, resources,
                                  {.content = false});
                return true;
            })) {
            return false;
        }
        return read("composited", [&](SkCanvas& canvas) {
            if (!behind(canvas)) return false;
            composite_effects(canvas, layer, content, config_.scale, resources);
            return true;
        });
    }

private:
    bool read_offscreen(SkSurface& surface, std::vector<std::uint8_t>& rgba, std::string* error) {
        auto recording = recorder_->snap();
        if (!recording) {
            set_error(error, "Skia Graphite produced no recording");
            return false;
        }
        skgpu::graphite::InsertRecordingInfo insertion{};
        insertion.fRecording = recording.get();
        if (!context_->insertRecording(insertion)) {
            set_error(error, "Skia Graphite could not insert the capture recording");
            return false;
        }
        if (!submit_graphite(skgpu::graphite::SyncToCpu::kNo, error)) return false;
        return read_target_rgba(surface, rgba, error);
    }

    int physical_width() const {
        return std::max(1, static_cast<int>(
            std::lround(static_cast<double>(config_.width) * config_.scale)));
    }

    int physical_height() const {
        return std::max(1, static_cast<int>(
            std::lround(static_cast<double>(config_.height) * config_.scale)));
    }

    bool configure_surface(std::string* error) {
        wgpu::SurfaceCapabilities capabilities{};
        surface_.GetCapabilities(adapter_, &capabilities);
        preferred_format_ = wgpu::TextureFormat::Undefined;
        for (std::size_t index = 0; index < capabilities.formatCount; ++index) {
            if (capabilities.formats[index] == wgpu::TextureFormat::BGRA8Unorm) {
                preferred_format_ = wgpu::TextureFormat::BGRA8Unorm;
                break;
            }
        }
        if (preferred_format_ == wgpu::TextureFormat::Undefined) {
            set_error(error, "Dawn surface does not support the required BGRA8Unorm format");
            return false;
        }

        preferred_mode_ = wgpu::PresentMode::Fifo;
        if (!config_.vsync) {
            for (std::size_t index = 0; index < capabilities.presentModeCount; ++index) {
                if (capabilities.presentModes[index] == wgpu::PresentMode::Immediate) {
                    preferred_mode_ = wgpu::PresentMode::Immediate;
                    break;
                }
            }
        }
        wgpu::SurfaceConfiguration configuration{};
        configuration.device = device_;
        configuration.format = preferred_format_;
        configuration.width = static_cast<std::uint32_t>(physical_width());
        configuration.height = static_cast<std::uint32_t>(physical_height());
        configuration.presentMode = preferred_mode_;
        configuration.usage = wgpu::TextureUsage::RenderAttachment |
                              wgpu::TextureUsage::TextureBinding |
                              wgpu::TextureUsage::CopySrc;
        surface_.Configure(&configuration);
#if SK_MILESTONE >= 160
        surface_needs_configure_ = false;
#endif
        evidence_.texture_format = "bgra8unorm";
        return true;
    }

    // The pixel format of the retained surface, and of every layer image
    // composited into it.
    SkImageInfo retained_info(int width, int height) const {
        return surface_
            ? SkImageInfo::Make(width, height, kBGRA_8888_SkColorType, kPremul_SkAlphaType,
                                SkColorSpace::MakeSRGB())
            : SkImageInfo::MakeN32Premul(width, height);
    }

    bool create_retained(std::string* error) {
        retained_image_.reset();
        retained_surface_.reset();
        retained_valid_ = false;
        int width = physical_width();
        int height = physical_height();
#if SK_MILESTONE >= 160
        retained_quality_ = render_policy().offscreen_scale();
        width = std::max(1, static_cast<int>(width * retained_quality_));
        height = std::max(1, static_cast<int>(height * retained_quality_));
#endif
        retained_surface_ = SkSurfaces::RenderTarget(recorder_.get(), retained_info(width, height));
        if (!retained_surface_) {
            set_error(error, "Skia Graphite could not allocate the retained GPU surface");
            return false;
        }
        if (surface_) {
            retained_image_ = SkSurfaces::AsImage(retained_surface_);
            if (!retained_image_) {
                retained_surface_.reset();
                set_error(error, "Skia Graphite could not sample the retained GPU surface");
                return false;
            }
        }
        return true;
    }

    bool create_recorder(std::string* error) {
        skgpu::graphite::RecorderOptions options;
#if SK_MILESTONE >= 160
        options.fGpuBudgetInBytes = pressure_.recorder_budget();
#endif
        recorder_ = context_->makeRecorder(options);
        if (recorder_) return true;
        set_error(error, "Skia Graphite could not create a recorder");
        return false;
    }

    // Whether the surface's device is lost or has been replaced.
    bool stale() const {
        return generation_ != core_->generation() || core_->current_lost();
    }

    // Whether the surface can draw on a live device. A loss of its device is
    // observed once: the loss is counted and every object on the dead device
    // released. With `recover`, a lost device is then replaced (or the
    // replacement another surface made is adopted) and the surface rebuilt.
    bool ensure_device(std::string* error, bool recover) {
        if (context_ && generation_ == core_->generation() && context_->isDeviceLost()) {
            core_->report_lost(generation_, "Skia Graphite reported the device lost");
        }
        if (!stale()) return true;
        if (context_) observe_loss();
        if (!recover) {
            set_error(error, core_->stats().terminal
                                 ? "the Dawn device was lost and could not be recreated"
                                 : "the Dawn device was lost; the next render recreates it");
            return false;
        }
        if (!core_->recover(error, surface_)) return false;
        if (rebuild_failures_ >= testing::kDeviceRecoveryAttempts) {
            set_error(error, "the surface could not be rebuilt on the new Dawn device after " +
                                 std::to_string(rebuild_failures_) + " attempts");
            return false;
        }
        const auto now = recovery_now();
        if (rebuild_failures_ > 0 && now < next_rebuild_) {
            const auto wait =
                std::chrono::duration_cast<std::chrono::milliseconds>(next_rebuild_ - now);
            set_error(error, "the Dawn device was lost; the surface's next rebuild attempt is in " +
                                 std::to_string(wait.count()) + " ms");
            return false;
        }
        if (!build_on_device(error)) {
            // The device is not at fault, so siblings keep it; this surface
            // retries on its own backoff.
            release_device();
            generation_ = 0;
            ++rebuild_failures_;
            next_rebuild_ = now + recovery_backoff(rebuild_failures_);
            return false;
        }
        rebuild_failures_ = 0;
        ++device_recoveries_;
        detail::trace_instant("graphics.device_recovered", "the surface was rebuilt on a new device");
        retained_valid_ = false;
        retained_reason_ = FullRepaintReason::device_recovered;
        return true;
    }

    void observe_loss() {
        core_->note_loss(generation_);
        ++device_losses_;
        detail::trace_instant("graphics.device_lost", "the Dawn device was lost");
        drop_all_layers(LayerInvalidation::device_lost);
        if (!device_loss_trimmed_) {
            device_loss_trimmed_ = true;
            caches_.clear();
            note_trim(CacheTrimReason::device_lost);
        }
        retained_valid_ = false;
        retained_reason_ = FullRepaintReason::previous_frame_failed;
        tracker_ = DamageTracker{};
        release_device();
    }

    // Releases every object that belongs to the surface's device. A lost
    // device's work never completes, so nothing is submitted or waited on.
    void release_device() {
        frame_surface_.reset();
        current_texture_ = nullptr;
        retained_image_.reset();
        retained_surface_.reset();
        recorder_.reset();
        context_.reset();
        gpu_timer_.reset();
        if (surface_) surface_.Unconfigure();
        queue_ = nullptr;
        device_ = nullptr;
        adapter_ = nullptr;
    }

    bool serves_partial_redraw(std::uint32_t version) const noexcept {
        return version >= kMinSupportedSceneVersion && version <= damage_model_version_;
    }

    // Records that the surface now matches its size, so the frame after it
    // restarts the settle count.
    void note_configured() {
        // A successful device/surface configuration starts a new device
        // lifetime.  The next loss must invalidate that device's resources
        // even if an earlier loss already accounted for a trim.
        device_loss_trimmed_ = false;
        resize_state_.request(static_cast<std::uint32_t>(physical_width()),
                              static_cast<std::uint32_t>(physical_height()));
        resize_state_.mark_configured();
        frame_configured_ = true;
    }

    void note_trim(CacheTrimReason reason) {
        ++trims_;
        last_trim_ = reason;
        if (detail::active_frame_trace_sink() != nullptr) {
            detail::trace_instant("graphics.cache_trim", to_string(reason));
        }
    }

    // The GPU time of a frame is known only once it has finished, so it is
    // reported with the first call after that.
    void trace_gpu_time() noexcept {
        if (detail::active_frame_trace_sink() == nullptr) return;
        if (!gpu_timer_ || !gpu_timer_->available || gpu_timer_->frame <= gpu_traced_frame_) return;
        gpu_traced_frame_ = gpu_timer_->frame;
        detail::trace_counter("graphics.gpu_ms",
                              static_cast<double>(gpu_timer_->nanoseconds) / 1.0e6);
    }

    void trace_cache(const char* bytes_name, const char* rate_name, const CacheStats& stats) {
        detail::trace_counter(bytes_name, static_cast<double>(stats.bytes));
        detail::trace_counter(rate_name, frame_hit_rate(stats));
    }

    void trace_frame(const FrameStats& stats) {
        if (detail::active_frame_trace_sink() == nullptr) return;
        if (stats.full_repaint) {
            detail::trace_instant("graphics.full_repaint",
                                  to_string(stats.full_repaint_reason).data());
        }
        detail::trace_counter("graphics.damage_pixels",
                              static_cast<double>(stats.damage_area_pixels));
        detail::trace_counter("graphics.damage_rects",
                              static_cast<double>(stats.damage_rects_after_coalescing));
        detail::trace_counter("graphics.paint_commands_recorded",
                              static_cast<double>(stats.paint_commands_recorded));
        detail::trace_counter("graphics.paint_commands_total",
                              static_cast<double>(stats.paint_commands_total));
        detail::trace_counter("graphics.cpu_ms", stats.cpu_milliseconds);
        detail::trace_counter("graphics.present_wait_ms", stats.present_wait_milliseconds);
        detail::trace_counter("graphics.layer_count", static_cast<double>(layer_count_));
        trace_cache("graphics.cache.paragraphs.bytes", "graphics.cache.paragraphs.hit_rate",
                    caches_.paragraphs.stats());
        trace_cache("graphics.cache.gradients.bytes", "graphics.cache.gradients.hit_rate",
                    caches_.gradients.stats());
        trace_cache("graphics.cache.textures.bytes", "graphics.cache.textures.hit_rate",
                    caches_.textures.stats());
    }

    // Called after each frame is submitted. Once a resize has settled, entries
    // no frame has used since the resize, such as gradients sized for the
    // sizes a live resize passed through, are dropped. A capture's internal
    // redraw is not a presented frame and does not count.
    void note_frame_presented() {
        if (internal_redraw_) return;
        resize_state_.note_frame(frame_configured_);
        frame_configured_ = false;
        if (trim_when_settled_ && resize_state_.settled()) {
            trim_when_settled_ = false;
            caches_.trim_unused_since(trim_since_frame_);
            note_trim(CacheTrimReason::resize_settled);
        }
    }


    PixelRect target_rect() const {
        return {0, 0, physical_width(), physical_height()};
    }

    void discard_tracked_damage(const Scene& scene) {
        tracker_.commit(scene, config_.scale);
        (void)tracker_.take_damage();
    }

    FullRepaintReason full_repaint_reason(
        const Scene& scene, const DamageRegion& damage,
        std::vector<PixelRect>& rects) const {
        if (!retained_valid_) return retained_reason_;
        if (!last_scene_) return FullRepaintReason::first_frame;
        if (!serves_partial_redraw(scene.scene_version)) {
            return FullRepaintReason::damage_model_version;
        }
        if (last_scene_->scene_version != scene.scene_version) {
            return FullRepaintReason::scene_version;
        }
        if (std::memcmp(&last_scene_->width, &scene.width, sizeof(float)) != 0 ||
            std::memcmp(&last_scene_->height, &scene.height, sizeof(float)) != 0 ||
            !same_color(last_scene_->background, scene.background)) {
            return FullRepaintReason::frame_changed;
        }
        if (reload_pending_) return FullRepaintReason::reload;
        const auto target = target_rect();
        const auto frame = frame_rect(scene, config_.scale);
        if (frame.left > target.left || frame.top > target.top ||
            frame.right < target.right || frame.bottom < target.bottom) {
            return FullRepaintReason::frame_mismatch;
        }
        const auto stats = damage.stats();
        if (damage.is_full_frame()) {
            return stats.collapsed_to_full_frame && !stats.explicit_full_frame
                ? FullRepaintReason::damage_threshold
                : FullRepaintReason::full_damage;
        }
        std::int64_t area = 0;
        for (const auto& rect : damage.rects()) {
            const auto clipped = intersection(rect, target);
            if (clipped.empty()) continue;
            rects.push_back(clipped);
            area += clipped.area();
        }
        if (area >= target.area()) return FullRepaintReason::full_damage;
        return FullRepaintReason::none;
    }

    bool draw_frame(const Scene& scene, FullRepaintReason forced,
                    const DamageRegion* damage, std::string* error,
                    bool count_frame = true) {
#if SK_MILESTONE >= 160
        oom_retry_ = false;
        if (draw_frame_once(scene, forced, damage, error, count_frame)) return true;
        if (!oom_retry_ || stale()) return false;
        oom_retry_ = false;
        if (error) error->clear();
        return draw_frame_once(scene, FullRepaintReason::previous_frame_failed, nullptr, error,
                               count_frame);
    }

    bool draw_frame_once(const Scene& scene, FullRepaintReason forced,
                         const DamageRegion* damage, std::string* error, bool count_frame) {
#endif
        const auto started = std::chrono::steady_clock::now();
        detail::FrameTraceSlice frame_slice("graphics.frame");
        if (!ensure_device(error, count_frame)) return false;
#if SK_MILESTONE >= 160
        if (context_ && (recorder_ || purge_pending_)) {
            if (purge_pending_) {
                drop_all_layers(LayerInvalidation::frame_failed);
                caches_.clear();
                retained_image_.reset();
                retained_surface_.reset();
                // Failed layer allocation can leave partial work in the recorder.
                recorder_.reset();
                context_->freeGpuResources();
                if (!create_recorder(error)) {
                    poll_graphite_pressure(error);
                    return false;
                }
                purge_pending_ = false;
            }
            pressure_.apply_budget(*context_, *recorder_);
            if (surface_ && surface_needs_configure_ && !configure_surface(error)) {
                poll_graphite_pressure(error);
                return false;
            }
            if (!retained_surface_ || retained_quality_ != render_policy().offscreen_scale()) {
                if (!create_retained(error)) {
                    poll_graphite_pressure(error);
                    return false;
                }
                forced = FullRepaintReason::previous_frame_failed;
            }
            if (render_policy().skip_optional_effects() && forced == FullRepaintReason::none)
                forced = FullRepaintReason::full_render;
        }
#endif
        if (!context_ || !recorder_ || !evidence_.available || !retained_surface_) {
            set_error(error, "Skia/Dawn surface is not initialized");
            return false;
        }
        trace_gpu_time();
        detail::FrameTraceSlice record_slice("graphics.record");

        std::vector<PaintCommandRange> ranges;
        auto commands = make_evaluated_paint_commands(scene, &ranges);
        unbound_plot_layers(commands, config_.scale);
        std::vector<ParagraphSlot> paragraphs(commands.size());
        // stats_ and layer_count_ describe the last submitted frame until
        // this one submits, so the per-frame cache counters must too.
        const auto last_submitted = caches_.frame_state();
        caches_.begin_frame();
        FrameResources resources{.meshes = {.recorder = recorder_.get()},
                                 .caches = &caches_,
                                 .scale = config_.scale};
        // A frame that is never submitted leaves no trace in the per-frame
        // telemetry; its lookups stay in the cumulative totals. A texture it
        // cached was never written on the GPU, so drop it and a later frame
        // uploads it again.
        struct UploadGuard final {
            detail::SkiaResourceCaches& caches;
            const FrameResources& resources;
            detail::SkiaResourceCaches::FrameState last_submitted;
            bool submitted = false;
            ~UploadGuard() {
                if (submitted) return;
                caches.restore(last_submitted);
                for (const auto& key : resources.uploaded) caches.textures.erase(key);
            }
        } upload_guard{caches_, resources, last_submitted};
        std::vector<ActiveLayer> layers;
        std::size_t layer_commands_recorded = 0;
        // A scene that partial redraw can serve caches only exact images, so a
        // partial frame and a full repaint agree whatever each surface cached.
        const LayerPlanOptions options{
            .count_frame = count_frame,
            .exact_only = serves_partial_redraw(scene.scene_version),
        };
        if (!prepare_layers(commands, ranges, options, paragraphs, resources, layers,
                            layer_commands_recorded, error)) {
            drop_all_layers(LayerInvalidation::frame_failed);
            retained_valid_ = false;
            retained_reason_ = FullRepaintReason::previous_frame_failed;
#if SK_MILESTONE >= 160
            poll_graphite_pressure(error);
#endif
            return false;
        }

        std::vector<PixelRect> rects;
        FullRepaintReason reason = forced;
        if (reason == FullRepaintReason::none && damage != nullptr) {
            reason = full_repaint_reason(scene, *damage, rects);
        } else if (reason == FullRepaintReason::none) {
            reason = FullRepaintReason::full_render;
        }
        const auto target = target_rect();
        std::vector<char> composited(commands.size(), 0);
        for (const auto& layer : layers) {
            std::fill(composited.begin() + static_cast<std::ptrdiff_t>(layer.begin),
                      composited.begin() + static_cast<std::ptrdiff_t>(layer.end), 1);
        }
        if (reason == FullRepaintReason::none &&
            !close_over_layers(scene, commands, config_.scale, target, composited, rects)) {
            reason = FullRepaintReason::full_damage;
        }
        if (reason == FullRepaintReason::none && damage != nullptr) {
            std::int64_t enclosed = 0;
            for (const auto& rect : rects) enclosed += rect.area();
            if (static_cast<double>(enclosed) >=
                damage->policy().full_repaint_fraction * static_cast<double>(target.area())) {
                reason = FullRepaintReason::damage_threshold;
            }
        }
        const bool full = reason != FullRepaintReason::none;

        FrameStats stats;
        stats.frame = stats_.frame + 1;
        stats.full_repaint = full;
        stats.full_repaint_reason = reason;
        stats.frame_area_pixels = target.area();
        if (damage != nullptr) {
            const auto damage_stats = damage->stats();
            stats.damage_rects_before_coalescing = damage_stats.rects_before_coalescing;
            stats.damage_rects_after_coalescing = damage_stats.rects_after_coalescing;
        }
        if (full) {
            stats.damage_area_pixels = target.area();
            stats.damage_rects_after_coalescing = 1;
            stats.damage_rects_before_coalescing =
                std::max<std::size_t>(1, stats.damage_rects_before_coalescing);
        } else {
            for (const auto& rect : rects) stats.damage_area_pixels += rect.area();
            stats.damage_rects_after_coalescing = rects.size();
        }
        stats.damage_fraction = stats.frame_area_pixels > 0
            ? static_cast<double>(stats.damage_area_pixels) /
                  static_cast<double>(stats.frame_area_pixels)
            : 0.0;

        retained_valid_ = false;
        retained_reason_ = FullRepaintReason::previous_frame_failed;
        stats.paint_commands_total = commands.size();
        std::vector<const ActiveLayer*> layer_at(commands.size(), nullptr);
        for (const auto& layer : layers) layer_at[layer.begin] = &layer;
        auto* canvas = retained_surface_->getCanvas();
        const auto fail = [&](int saved) {
            canvas->restoreToCount(saved);
            drop_all_layers(LayerInvalidation::frame_failed);
#if SK_MILESTONE >= 160
            poll_graphite_pressure(error);
#endif
            return false;
        };
        if (full) {
            const int saved = canvas->save();
            canvas->resetMatrix();
            canvas->clear(sk_color(scene.background));
#if SK_MILESTONE >= 160
            if (retained_quality_ != 1.0f)
                canvas->scale(static_cast<float>(retained_surface_->width()) / physical_width(),
                              static_cast<float>(retained_surface_->height()) / physical_height());
#endif
            canvas->scale(config_.scale, config_.scale);
            std::size_t recorded = 0;
            const bool batch_rectangles = rectangle_batching.load();
            for (std::size_t index = 0; index < commands.size(); ++index) {
                if (const auto* layer = layer_at[index]; layer != nullptr) {
                    composite_layer(*canvas, *layer, config_.scale, resources);
                    index = layer->end - 1U;
                    continue;
                }
                if (is_effect_layer(commands[index])) {
                    const auto end = layer_end(commands, index);
                    if (!draw_effect_group(*canvas, commands, index, end, paragraphs, resources,
                                           error, &recorded, nullptr)) {
                        return fail(saved);
                    }
                    index = end - 1U;
                    continue;
                }
                // Leave clips, masks, layers, cached images and partial
                // damage on their existing replay paths.
                if (batch_rectangles && canvas->getSaveCount() == saved + 1 &&
                    batchable_rectangle(commands[index], config_.scale)) {
                    auto end = index + 1U;
                    while (end < commands.size() && end - index < kRectangleBatchLimit &&
                           layer_at[end] == nullptr &&
                           batchable_rectangle(commands[end], config_.scale) &&
                           same_color(commands[index].fill, commands[end].fill)) {
                        ++end;
                    }
                    if (end - index > 1U && draw_rectangle_batch(*canvas, commands, index, end)) {
                        recorded += end - index;
                        index = end - 1U;
                        continue;
                    }
                }
                if (!paint_command(*canvas, commands[index], config_.font_directory,
                                   resources, error, &paragraphs[index])) {
                    return fail(saved);
                }
                ++recorded;
            }
            canvas->restoreToCount(saved);
            stats.paint_commands_recorded = recorded + layer_commands_recorded;
            stats.paint_command_draws = recorded;
        } else if (!rects.empty()) {
            const auto extents = paint_command_extents(scene, commands, config_.scale);
            std::vector<bool> drawn(commands.size(), false);
            for (const auto& rect : rects) {
                const int saved = canvas->save();
                canvas->resetMatrix();
                canvas->clipRect(
                    SkRect::Make(SkIRect::MakeLTRB(rect.left, rect.top, rect.right, rect.bottom)),
                    SkClipOp::kIntersect, false);
                canvas->clear(sk_color(scene.background));
                canvas->scale(config_.scale, config_.scale);
                for (std::size_t index = 0; index < commands.size(); ++index) {
                    if (const auto* layer = layer_at[index]; layer != nullptr) {
                        if (overlaps(layer->area, rect)) {
                            composite_layer(*canvas, *layer, config_.scale, resources);
                        }
                        index = layer->end - 1U;
                        continue;
                    }
                    if (is_effect_layer(commands[index])) {
                        const auto end = layer_end(commands, index);
                        const auto painted = effect_paint_extent(commands[index], config_.scale);
                        if (!painted || overlaps(*painted, rect)) {
                            std::size_t members = 0;
                            if (!draw_effect_group(*canvas, commands, index, end, paragraphs,
                                                   resources, error, &members, &drawn)) {
                                return fail(saved);
                            }
                            stats.paint_command_draws += members;
                        }
                        index = end - 1U;
                        continue;
                    }
                    if (extents[index] && !overlaps(*extents[index], rect)) continue;
                    if (!paint_command(*canvas, commands[index], config_.font_directory,
                                       resources, error, &paragraphs[index])) {
                        return fail(saved);
                    }
                    drawn[index] = true;
                    ++stats.paint_command_draws;
                }
                canvas->restoreToCount(saved);
            }
            stats.paint_commands_recorded =
                static_cast<std::size_t>(std::count(drawn.begin(), drawn.end(), true)) +
                layer_commands_recorded;
        } else {
            stats.paint_commands_recorded = layer_commands_recorded;
        }

        record_slice.end();
        if (damage_overlay_) {
            if (full) {
                overlay_rects_.assign(1, target);
            } else {
                overlay_rects_ = rects;
            }
            overlay_full_ = full;
        }
        if (!submit_frame(&stats, nullptr, error)) {
            drop_all_layers(LayerInvalidation::frame_failed);
            return false;
        }
        // A loss while the frame was recorded or submitted fails the frame:
        // its pixels may never land, and the next render recovers.
        if (stale()) {
            set_error(error, "the Dawn device was lost while the frame was submitted");
            return false;
        }
        upload_guard.submitted = true;
        if (count_frame) core_->note_frame(generation_);
#if SK_MILESTONE >= 160
        if (!internal_redraw_) committed_policy_ = pressure_.policy;
        if (count_frame) pressure_.policy.observe(::vellum::detail::GraphiteEvent::clean_frame);
#endif
        layer_count_ = resources.layers;
        note_frame_presented();
        retained_valid_ = true;
        retained_reason_ = FullRepaintReason::none;
        reload_pending_ = false;
        last_scene_ = scene;
        stats.cpu_milliseconds = std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - started).count();
        stats_ = stats;
        if (!internal_redraw_) trace_frame(stats);
        return true;
    }

    // The device pixels an effect group's filters can read to paint the
    // target: the target grown by the chain's radius, so content just past
    // the viewport still contributes the blur or shadow it casts into view.
    PixelRect effect_input_rect(const PaintCommand& layer) const {
        const auto target = target_rect();
        const float reach = std::ceil(
            std::max(0.0F, effect_chain_cost(layer.effects).total.radius) * config_.scale);
        const auto grow = static_cast<std::int32_t>(
            std::min(reach, static_cast<float>(std::numeric_limits<std::int32_t>::max() / 4))) +
            kExtentMargin;
        return {target.left - grow, target.top - grow, target.right + grow,
                target.bottom + grow};
    }

    // The device-pixel extent a layer's image must cover: every member's paint
    // extent under its transform, with text measured, clipped to `clip` (the
    // target, unless the layer's effects read past it).
    // `std::nullopt` when an extent is not finite or text cannot be measured.
    std::optional<PixelRect> layer_extent(const std::vector<PaintCommand>& commands,
                                          std::size_t begin, std::size_t end,
                                          std::vector<ParagraphSlot>& paragraphs,
                                          std::optional<PixelRect> clip = std::nullopt) const {
        PixelRect extent{};
        for (auto index = begin; index < end; ++index) {
            const auto& command = commands[index];
            if (is_effect_layer(command)) {
                // A nested effect group paints its declared area, past its
                // members by the chain's radius.
                const auto painted = effect_paint_extent(command, config_.scale);
                extent = bounding_union(extent, painted ? *painted : target_rect());
                continue;
            }
            if (!draws_content(command.kind)) continue;
            if (!sane_box(command.bounds)) return std::nullopt;
            Rect local = command.kind == PaintCommand::Kind::plot
                             ? plot_grid_rect(command.bounds, config_.scale)
                             : paint_extent(command).rect;
            if (command.kind == PaintCommand::Kind::text) {
                const auto measured =
                    measured_text_extent(command, config_.font_directory, paragraphs[index], nullptr);
                if (!measured) return std::nullopt;
                local = *measured;
            }
            const auto pixels =
                to_pixel_rect(transformed_bounds(command.transform, local), config_.scale);
            if (!pixels) return std::nullopt;
            if (pixels->empty()) continue;
            extent = bounding_union(extent, {pixels->left - kExtentMargin,
                                             pixels->top - kExtentMargin,
                                             pixels->right + kExtentMargin,
                                             pixels->bottom + kExtentMargin});
        }
        return intersection(extent, clip ? *clip : target_rect());
    }

    ActiveLayer active_layer(const std::vector<PaintCommand>& commands, std::size_t begin,
                             std::size_t end, float opacity, BlendMode blend,
                             const LayerImage* image) const {
        ActiveLayer active{
            .begin = begin, .end = end, .opacity = opacity, .blend_mode = blend, .image = image};
        active.area = image->extent;
        if (is_effect_layer(commands[begin])) {
            active.effects = &commands[begin];
            const auto painted = effect_paint_extent(commands[begin], config_.scale);
            active.area = painted ? intersection(*painted, target_rect()) : target_rect();
        }
        return active;
    }

    // Draws [first, last), drawing each effect group through
    // `draw_effect_group`. `recorded` counts the paint commands drawn and
    // `drawn`, when set, marks them.
    bool paint_members(SkCanvas& canvas, const std::vector<PaintCommand>& commands,
                       std::size_t first, std::size_t last,
                       std::vector<ParagraphSlot>& paragraphs, FrameResources& resources,
                       std::string* error, std::size_t* recorded, std::vector<bool>* drawn) {
        for (auto index = first; index < last; ++index) {
            if (is_effect_layer(commands[index])) {
                const auto end = std::min(layer_end(commands, index), last);
                if (!draw_effect_group(canvas, commands, index, end, paragraphs, resources, error,
                                       recorded, drawn)) {
                    return false;
                }
                index = end - 1U;
                continue;
            }
            if (!paint_command(canvas, commands[index], config_.font_directory, resources, error,
                               &paragraphs[index])) {
                return false;
            }
            if (recorded != nullptr) ++*recorded;
            if (drawn != nullptr) (*drawn)[index] = true;
        }
        return true;
    }

    // Records the members of the effect group [begin, end) into an image
    // covering their device-pixel extent. `image` stays empty when they paint
    // nothing; false when the image cannot be recorded.
    bool record_effect_content(const std::vector<PaintCommand>& commands, std::size_t begin,
                               std::size_t end, const PixelRect& extent,
                               std::vector<ParagraphSlot>& paragraphs, FrameResources& resources,
                               std::string* error, std::size_t* recorded,
                               std::vector<bool>* drawn, LayerImage& image) {
        image = {};
        if (extent.empty()) return true;
        sk_sp<SkSurface> surface;
#if SK_MILESTONE >= 160
        if (take_injection(ooming_effect_layers)) {
            device_.InjectError(wgpu::ErrorType::OutOfMemory, "Vellum effect layer pressure test");
        } else
#endif
        {
            surface = SkSurfaces::RenderTarget(
                recorder_.get(),
                retained_info(static_cast<int>(extent.width()), static_cast<int>(extent.height())));
        }
        if (!surface) {
            set_error(error, "Skia Graphite could not allocate an effect layer");
            return false;
        }
        auto* offscreen = surface->getCanvas();
        offscreen->clear(SkColors::kTransparent);
        offscreen->translate(static_cast<float>(-extent.left), static_cast<float>(-extent.top));
        offscreen->scale(config_.scale, config_.scale);
        if (!paint_members(*offscreen, commands, begin + 1U, end - 1U, paragraphs, resources,
                           error, recorded, drawn)) {
            return false;
        }
        image = {SkSurfaces::AsImage(surface), extent};
        if (!image.image) {
            set_error(error, "Skia Graphite could not sample an effect layer");
            return false;
        }
        resources.effect_layers.push_back(std::move(surface));
        ++resources.layers;
        return true;
    }

    // Draws the effect group [begin, end), whose `begin_layer` carries the
    // effects: its members into an offscreen image, the same image the layer
    // cache keeps, then the backdrop and the image through the chain. A group
    // whose extent cannot be measured draws its members directly, without
    // effects.
    bool draw_effect_group(SkCanvas& canvas, const std::vector<PaintCommand>& commands,
                           std::size_t begin, std::size_t end,
                           std::vector<ParagraphSlot>& paragraphs, FrameResources& resources,
                           std::string* error, std::size_t* recorded, std::vector<bool>* drawn) {
#if SK_MILESTONE >= 160
        if (render_policy().skip_optional_effects()) {
            const auto& group = commands[begin];
            if (group.opacity >= 1.0f && group.blend_mode == BlendMode::normal) {
                return paint_members(canvas, commands, begin + 1U, end - 1U, paragraphs,
                                     resources, error, recorded, drawn);
            }
            const int saved = canvas.getSaveCount();
            if (!paint_command(canvas, group, config_.font_directory, resources, error,
                               &paragraphs[begin])) return false;
            const bool painted = paint_members(canvas, commands, begin + 1U, end - 1U,
                                               paragraphs, resources, error, recorded, drawn);
            canvas.restoreToCount(saved);
            return painted;
        }
#endif
        const auto extent = layer_extent(commands, begin + 1U, end - 1U, paragraphs,
                                         effect_input_rect(commands[begin]));
        if (!extent) {
            return paint_members(canvas, commands, begin + 1U, end - 1U, paragraphs, resources,
                                 error, recorded, drawn);
        }
        LayerImage image;
        if (!record_effect_content(commands, begin, end, *extent, paragraphs, resources, error,
                                   recorded, drawn, image)) {
            return false;
        }
        composite_effects(canvas, commands[begin], image.image ? &image : nullptr, config_.scale,
                          resources);
        return true;
    }

    // Plans the frame's cached layers and records every image that must be
    // rebuilt. Layers whose image cannot be recorded are drawn directly.
    bool prepare_layers(const std::vector<PaintCommand>& commands,
                        const std::vector<PaintCommandRange>& ranges,
                        const LayerPlanOptions& options,
                        std::vector<ParagraphSlot>& paragraphs,
                        FrameResources& resources, std::vector<ActiveLayer>& layers,
                        std::size_t& recorded, std::string* error) {
#if SK_MILESTONE >= 160
        if (render_policy().skip_optional_effects()) return true;
#endif
        const auto planned =
            layer_cache_.plan(commands, ranges, target_rect().area(), options);
        release_dropped_layers();
        layers.reserve(planned.size());
        for (const auto& layer : planned) {
            const float opacity = layer.opacity_layer ? commands[layer.begin].opacity : 1.0F;
            const auto blend =
                layer.opacity_layer ? commands[layer.begin].blend_mode : BlendMode::normal;
            const std::size_t content_begin = layer.opacity_layer ? layer.begin + 1U : layer.begin;
            const std::size_t content_end = layer.opacity_layer ? layer.end - 1U : layer.end;
            if (!layer.build) {
                const auto found = layer_images_.find(layer.node_id);
                if (found == layer_images_.end()) {
                    layer_cache_.abandon(layer.node_id, LayerInvalidation::frame_failed);
                    continue;
                }
                layer_cache_.record_hit(layer.node_id);
                layers.push_back(
                    active_layer(commands, layer.begin, layer.end, opacity, blend, &found->second));
                continue;
            }
            // An effect group's image keeps what its filters read from past
            // the target, as the direct path's does.
            const auto clip = layer.opacity_layer && is_effect_layer(commands[layer.begin])
                                  ? std::optional<PixelRect>(effect_input_rect(commands[layer.begin]))
                                  : std::nullopt;
            const auto extent =
                layer_extent(commands, content_begin, content_end, paragraphs, clip);
            if (!extent || extent->empty()) {
                (void)layer_cache_.admit(layer.node_id, 0);
                continue;
            }
            if (!layer_cache_.admit(layer.node_id, extent->area())) continue;
            const auto info = retained_info(static_cast<int>(extent->width()),
                                            static_cast<int>(extent->height()));
            auto surface = SkSurfaces::RenderTarget(recorder_.get(), info);
            sk_sp<SkImage> image = surface ? SkSurfaces::AsImage(surface) : nullptr;
            if (!image) {
                layer_cache_.abandon(layer.node_id, LayerInvalidation::frame_failed);
                continue;
            }
            auto* canvas = surface->getCanvas();
            canvas->clear(SkColors::kTransparent);
            canvas->translate(static_cast<float>(-extent->left),
                              static_cast<float>(-extent->top));
            canvas->scale(config_.scale, config_.scale);
            if (!paint_members(*canvas, commands, content_begin, content_end, paragraphs,
                               resources, error, &recorded, nullptr)) {
                return false;
            }
            auto& stored = layer_images_[layer.node_id];
            stored = {std::move(image), *extent};
            layers.push_back(active_layer(commands, layer.begin, layer.end, opacity, blend, &stored));
        }
        return true;
    }

    // Releases the images the cache dropped.
    void release_dropped_layers() {
        for (const auto& dropped : layer_cache_.take_dropped()) {
            layer_images_.erase(dropped.node_id);
        }
    }

    void drop_all_layers(LayerInvalidation reason) {
        layer_cache_.invalidate_all(reason);
        (void)layer_cache_.take_dropped();
        layer_images_.clear();
    }

    bool acquire_frame_surface(std::string* error) {
        frame_surface_.reset();
        wgpu::SurfaceTexture texture{};
        surface_.GetCurrentTexture(&texture);
        if (texture.status != wgpu::SurfaceGetCurrentTextureStatus::SuccessOptimal &&
            texture.status != wgpu::SurfaceGetCurrentTextureStatus::SuccessSuboptimal) {
            set_error(error, "Dawn could not acquire the native surface texture");
            return false;
        }
        current_texture_ = std::move(texture.texture);
        const auto backend_texture =
            skgpu::graphite::BackendTextures::MakeDawn(current_texture_.Get());
        if (!backend_texture.isValid()) {
            set_error(error, "Skia rejected Dawn's native surface texture");
            current_texture_ = nullptr;
            return false;
        }
        frame_surface_ = SkSurfaces::WrapBackendTexture(
            recorder_.get(), backend_texture, kBGRA_8888_SkColorType,
            SkColorSpace::MakeSRGB(), nullptr);
        if (!frame_surface_) {
            set_error(error, "Skia could not wrap Dawn's native surface texture");
            current_texture_ = nullptr;
            return false;
        }
        return true;
    }

    bool submit_frame(FrameStats* stats, std::vector<std::uint8_t>* rgba,
                      std::string* error) {
        detail::FrameTraceSlice submit_slice("graphics.submit");
        sk_sp<SkSurface> overlay_target;
        if (surface_) {
            const auto waiting = std::chrono::steady_clock::now();
            bool acquired = false;
            {
                detail::FrameTraceSlice wait_slice("graphics.present_wait");
                acquired = acquire_frame_surface(error);
            }
            if (!acquired) {
#if SK_MILESTONE >= 160
                poll_graphite_pressure(error);
#endif
                return false;
            }
            if (stats != nullptr) {
                stats->present_wait_milliseconds = std::chrono::duration<double, std::milli>(
                    std::chrono::steady_clock::now() - waiting).count();
            }
            SkPaint copy;
            copy.setBlendMode(SkBlendMode::kSrc);
#if SK_MILESTONE >= 160
            if (retained_quality_ != 1.0f) {
                frame_surface_->getCanvas()->drawImageRect(
                    retained_image_, SkRect::MakeWH(physical_width(), physical_height()),
                    SkSamplingOptions(SkFilterMode::kLinear), &copy);
            } else
#endif
            {
                frame_surface_->getCanvas()->drawImage(
                    retained_image_, 0.0F, 0.0F, SkSamplingOptions(), &copy);
            }
            if (damage_overlay_) {
                draw_damage_overlay(*frame_surface_->getCanvas(), overlay_rects_, overlay_full_);
                ++overlay_presented_;
            }
        } else if (rgba != nullptr && damage_overlay_ && !overlay_rects_.empty()) {
            overlay_target = SkSurfaces::RenderTarget(
                recorder_.get(), retained_info(physical_width(), physical_height()));
            auto shown = SkSurfaces::AsImage(retained_surface_);
            if (overlay_target && shown) {
                SkPaint copy;
                copy.setBlendMode(SkBlendMode::kSrc);
                overlay_target->getCanvas()->drawImageRect(
                    shown, SkRect::MakeWH(physical_width(), physical_height()),
                    SkSamplingOptions(), &copy);
                draw_damage_overlay(*overlay_target->getCanvas(), overlay_rects_, overlay_full_);
            } else {
                overlay_target.reset();
            }
        }

        auto recording = recorder_->snap();
        if (!recording) {
            set_error(error, "Skia Graphite produced no recording");
#if SK_MILESTONE >= 160
            submit_graphite(skgpu::graphite::SyncToCpu::kNo, error);
#endif
            current_texture_ = nullptr;
            frame_surface_.reset();
            return false;
        }
        skgpu::graphite::InsertRecordingInfo insertion{};
        insertion.fRecording = recording.get();
        if (gpu_stats_supported_ && stats != nullptr) {
            if (!gpu_timer_) gpu_timer_ = std::make_shared<GpuTimer>();
            insertion.fGpuStatsFlags = skgpu::GpuStatsFlags::kElapsedTime;
            insertion.fFinishedContext = new GpuTimerContext{gpu_timer_, stats->frame};
            insertion.fFinishedWithStatsProc = record_gpu_time;
        }
        const auto probe_status = context_->insertRecording(insertion);
        PROBE("frame insert ok=%d status=%d message='%s' stats=%d readback=%d",
              static_cast<int>(static_cast<bool>(probe_status)),
              static_cast<int>(static_cast<skgpu::graphite::InsertStatus::V>(probe_status)),
              std::string(probe_status.message()).c_str(),
              static_cast<int>(insertion.fFinishedWithStatsProc != nullptr), static_cast<int>(rgba != nullptr));
        if (!probe_status) {
            set_error(error, "Skia Graphite could not insert the frame recording");
#if SK_MILESTONE >= 160
            submit_graphite(skgpu::graphite::SyncToCpu::kNo, error);
#endif
            current_texture_ = nullptr;
            frame_surface_.reset();
            return false;
        }
        if (!submit_graphite(skgpu::graphite::SyncToCpu::kNo, error)) return false;
        if (rgba == nullptr && probe_env("VELLUM_PROBE_READ_AFTER")) {
            std::vector<std::uint8_t> now;
            std::string why;
            const bool read = read_target_rgba(*retained_surface_, now, &why);
            const std::size_t mid = now.size() / 8 * 4;
            if (now.size() > mid + 3) {
                PROBE("read right after the frame ok=%d first=%d,%d,%d,%d middle=%d,%d,%d,%d",
                      static_cast<int>(read), now[0], now[1], now[2], now[3], now[mid], now[mid + 1],
                      now[mid + 2], now[mid + 3]);
            } else {
                PROBE("read right after the frame ok=%d %s", static_cast<int>(read), why.c_str());
            }
        }
        if (take_injection(losing_frames)) core_->force_loss();
#if SK_MILESTONE >= 160
        if (stale()) {
            set_error(error, "the Dawn device was lost while the frame was submitted");
            current_texture_ = nullptr;
            frame_surface_.reset();
            return false;
        }
#endif

        if (rgba != nullptr) {
            SkSurface& source = surface_ ? *frame_surface_
                : overlay_target       ? *overlay_target
                                       : *retained_surface_;
            if (!read_target_rgba(source, *rgba, error)) {
                current_texture_ = nullptr;
                frame_surface_.reset();
                return false;
            }
        }

        submit_slice.end();
        if (surface_) {
            detail::FrameTraceSlice present_slice("graphics.present");
#if SK_MILESTONE >= 160
            if (!poll_graphite_pressure(error)) return false;
            const auto status = surface_.Present();
#else
            surface_.Present();
#endif
            current_texture_ = nullptr;
            frame_surface_.reset();
#if SK_MILESTONE >= 160
            if (!poll_graphite_pressure(error)) return false;
            if (status != wgpu::Status::Success) {
                surface_.Unconfigure();
                surface_needs_configure_ = true;
                set_error(error, "Dawn could not present the native surface texture");
                return false;
            }
#endif
            if (stats != nullptr) stats->presented = true;
        }
        core_->instance().ProcessEvents();
        return true;
    }

    bool submit_graphite(skgpu::graphite::SyncToCpu sync, std::string* error = nullptr) {
        const bool probe_submitted = static_cast<bool>(context_->submit(sync));
        PROBE("submit sync=%d ok=%d", static_cast<int>(sync == skgpu::graphite::SyncToCpu::kYes),
              static_cast<int>(probe_submitted));
        if (!probe_submitted && !stale()) {
            gpu_runtime::detail::log_error("Vellum graphics: Graphite could not submit its work");
            gpu_runtime::emit_gpu_diagnostic(gpu_runtime::GpuDiagnosticSeverity::error,
                                             "vellum.graphics.submit_failed",
                                             "Graphite could not submit its work");
        }
        if (take_injection(invalid_submits))
            device_.InjectError(wgpu::ErrorType::Validation, "Vellum submit validation test");
#if SK_MILESTONE >= 160
        if (take_injection(ooming_submits))
            device_.InjectError(wgpu::ErrorType::OutOfMemory, "Vellum submit pressure test");
        return poll_graphite_pressure(error);
#else
        (void)error;
        return true;
#endif
    }

#if SK_MILESTONE >= 160
    bool poll_graphite_pressure(std::string* error) {
        core_->instance().ProcessEvents();
        const auto dawn_epoch = core_->oom_epoch();
        const bool oom = dawn_epoch != dawn_oom_seen_;
        const auto action = pressure_.poll(
            *context_, recorder_.get(), oom, stale(), [](auto sample) {
                char message[192];
                std::snprintf(message, sizeof(message),
                              "instance_id=%llu budget_bytes=%zu resource_bytes=%zu",
                              static_cast<unsigned long long>(sample.instance_id),
                              sample.budget, sample.resource_bytes);
                detail::trace_instant("graphics.graphite_oom", message);
                gpu_runtime::emit_gpu_diagnostic(gpu_runtime::GpuDiagnosticSeverity::warning,
                                                 "vellum.graphics.graphite_oom", message);
            });
        dawn_oom_seen_ = dawn_epoch;
        if (!action.retry) return true;

        retained_valid_ = false;
        retained_reason_ = FullRepaintReason::previous_frame_failed;
        frame_surface_.reset();
        current_texture_ = nullptr;
        if (surface_ && !surface_needs_configure_ && !action.rebuild) {
            surface_.Unconfigure();
            surface_needs_configure_ = true;
        }
        if (action.rebuild) {
            core_->report_lost(generation_, "Graphite submission saw a lost device");
            set_error(error, "the Dawn device was lost while submitting Graphite work");
        } else {
            oom_retry_ = true;
            purge_pending_ = action.purge;
            set_error(error, "Graphite ran out of GPU memory");
        }
        return false;
    }

    // Reconstructing a committed scene must use the quality it committed with.
    // Pressure from a rejected frame only affects the next render attempt.
    const ::vellum::detail::GraphitePressurePolicy& render_policy() const {
        return internal_redraw_ ? committed_policy_ : pressure_.policy;
    }

    ::vellum::detail::GraphitePressurePolicy committed_policy_;
    ::vellum::detail::GraphitePressure pressure_;
    std::uint64_t dawn_oom_seen_ = 0;
    float retained_quality_ = 1.0f;
    bool surface_needs_configure_ = false;
    bool oom_retry_ = false;
    bool purge_pending_ = false;
#endif

    bool read_frame(std::vector<std::uint8_t>& rgba, std::string* error) {
        return submit_frame(nullptr, &rgba, error);
    }

    bool read_target_rgba(
        SkSurface& target, std::vector<std::uint8_t>& rgba, std::string* error) {
        const auto pixel_width = static_cast<std::uint32_t>(physical_width());
        const auto pixel_height = static_cast<std::uint32_t>(physical_height());
        const auto byte_count = checked_image_byte_count(
            pixel_width, pixel_height, 4U);
        if (!byte_count) {
            set_error(error, "GPU readback dimensions exceed addressable storage");
            return false;
        }
        const auto image_info = SkImageInfo::Make(
            physical_width(), physical_height(), kRGBA_8888_SkColorType,
            kPremul_SkAlphaType, SkColorSpace::MakeSRGB());
        const auto row_bytes = static_cast<std::size_t>(pixel_width) * 4U;

        struct ReadbackState final {
            std::size_t row_bytes = 0;
            std::size_t byte_count = 0;
            std::vector<std::uint8_t> pixels;
            std::atomic_bool finished{false};
            bool ok = false;
        };
        auto state = std::make_shared<ReadbackState>();
        state->row_bytes = row_bytes;
        state->byte_count = *byte_count;

        auto callback = [](SkImage::ReadPixelsContext context,
                           std::unique_ptr<const SkImage::AsyncReadResult> result) {
            std::unique_ptr<std::shared_ptr<ReadbackState>> owner(
                static_cast<std::shared_ptr<ReadbackState>*>(context));
            auto state = owner ? *owner : nullptr;
            if (!state) return;
            if (!result || result->count() < 1 || result->data(0) == nullptr ||
                result->rowBytes(0) < state->row_bytes) {
                state->finished.store(true, std::memory_order_release);
                return;
            }
            const auto* source = static_cast<const std::uint8_t*>(result->data(0));
            state->pixels.resize(state->byte_count);
            const auto height = state->byte_count / state->row_bytes;
            for (std::size_t y = 0; y < height; ++y) {
                std::memcpy(
                    state->pixels.data() + y * state->row_bytes,
                    source + y * result->rowBytes(0),
                    state->row_bytes);
            }
            state->ok = true;
            state->finished.store(true, std::memory_order_release);
        };

        auto* callback_state = new std::shared_ptr<ReadbackState>(state);
        context_->asyncRescaleAndReadPixels(
            &target,
            image_info,
            SkIRect::MakeWH(target.width(), target.height()),
            SkImage::RescaleGamma::kSrc,
            SkImage::RescaleMode::kNearest,
            callback,
            callback_state);
        if (!submit_graphite(skgpu::graphite::SyncToCpu::kYes, error)) return false;

        const auto deadline =
            std::chrono::steady_clock::now() + std::chrono::seconds(5);
        while (!state->finished.load(std::memory_order_acquire) &&
               std::chrono::steady_clock::now() < deadline) {
            context_->checkAsyncWorkCompletion();
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        if (!state->finished.load(std::memory_order_acquire)) {
            set_error(error, "Skia GPU readback timed out");
            return false;
        }
        if (!state->ok) {
            set_error(error, "Skia GPU readback completed without pixels");
            return false;
        }
        rgba = std::move(state->pixels);
        return true;
    }

    Config config_{};
    GpuEvidence evidence_{};
    std::optional<Scene> last_scene_;
    std::shared_ptr<detail::DawnDeviceCore> core_;
    std::uint64_t generation_ = 0;
    std::uint64_t device_losses_ = 0;
    std::uint64_t device_recoveries_ = 0;
    std::uint32_t rebuild_failures_ = 0;
    std::chrono::steady_clock::time_point next_rebuild_{};
    wgpu::Adapter adapter_;
    wgpu::Device device_;
    wgpu::Queue queue_;
    wgpu::Surface surface_;
    wgpu::Texture current_texture_;
    wgpu::TextureFormat preferred_format_ = wgpu::TextureFormat::Undefined;
    wgpu::PresentMode preferred_mode_ = wgpu::PresentMode::Fifo;
    std::unique_ptr<skgpu::graphite::Context> context_;
    std::unique_ptr<skgpu::graphite::Recorder> recorder_;
    sk_sp<SkSurface> frame_surface_;
    sk_sp<SkSurface> retained_surface_;
    sk_sp<SkImage> retained_image_;
    bool retained_valid_ = false;
    FullRepaintReason retained_reason_ = FullRepaintReason::first_frame;
    bool reload_pending_ = false;
    // The newest scene version this surface redraws from damage alone.
    std::uint32_t damage_model_version_ = kDamageModelSceneVersion;
    DamageTracker tracker_;
    LayerCache layer_cache_;
    std::unordered_map<std::string, LayerImage> layer_images_;
    FrameStats stats_{};
    bool gpu_stats_supported_ = false;
    std::shared_ptr<GpuTimer> gpu_timer_;
    detail::SkiaResourceCaches caches_;
    std::size_t layer_count_ = 0;
    gpu_runtime::SwapchainResizeState resize_state_;
    bool frame_configured_ = false;
    bool trim_when_settled_ = false;
    std::uint64_t trim_since_frame_ = 0;
    bool internal_redraw_ = false;
    bool damage_overlay_ = false;
    bool overlay_full_ = false;
    std::uint64_t overlay_presented_ = 0;
    std::vector<PixelRect> overlay_rects_;
    std::uint64_t gpu_traced_frame_ = 0;
    bool device_loss_trimmed_ = false;
    std::vector<LoweringDiagnostic> diagnostics_;
    std::uint64_t trims_ = 0;
    CacheTrimReason last_trim_ = CacheTrimReason::none;
};

std::optional<Rect> SkiaDawnSurfaceTestAccess::measure_layer_text_extent(
    const PaintCommand& command, std::string_view directory, std::string* error) {
    ParagraphSlot slot;
    return measured_text_extent(command, directory, slot, error);
}

std::vector<std::uint32_t> SkiaDawnSurfaceTestAccess::unresolved_code_points(
    const PaintCommand& command, std::string_view directory, std::string* error) {
    ParagraphSlot slot;
    if (!measured_text_extent(command, directory, slot, error)) return {};
    return slot.unresolved;
}

SkiaDawnSurface::SkiaDawnSurface(std::unique_ptr<Impl> impl) noexcept
    : impl_(std::move(impl)) {}

SkiaDawnSurface::~SkiaDawnSurface() = default;
SkiaDawnSurface::SkiaDawnSurface(SkiaDawnSurface&&) noexcept = default;
SkiaDawnSurface& SkiaDawnSurface::operator=(SkiaDawnSurface&&) noexcept = default;

std::unique_ptr<SkiaDawnSurface> SkiaDawnSurface::create(
    const Config& config, std::string* error) {
    return create_with_device(config, nullptr, error);
}

std::unique_ptr<SkiaDawnSurface> SkiaDawnSurface::create_with_device(
    const Config& config, std::shared_ptr<SkiaDawnDevice> device, std::string* error) {
    auto implementation = std::make_unique<Impl>();
    if (!implementation->initialize(config, device ? device->core_ : nullptr, error)) {
        return nullptr;
    }
    return std::unique_ptr<SkiaDawnSurface>(
        new SkiaDawnSurface(std::move(implementation)));
}

SkiaDawnDevice::SkiaDawnDevice(std::shared_ptr<detail::DawnDeviceCore> core) noexcept
    : core_(std::move(core)) {}

SkiaDawnDevice::~SkiaDawnDevice() = default;

std::shared_ptr<SkiaDawnDevice> SkiaDawnDevice::create(std::string* error) {
    auto core = std::make_shared<detail::DawnDeviceCore>();
    if (!core->create_instance(error) || !core->acquire(error)) return nullptr;
    return std::shared_ptr<SkiaDawnDevice>(new SkiaDawnDevice(std::move(core)));
}

DeviceRecoveryStats SkiaDawnDevice::recovery_stats() const {
    return core_->stats();
}

bool SkiaDawnSurface::measure_text(
    const std::vector<TextRun>& runs,
    TextMetrics& metrics,
    std::string_view requested_font_directory,
    std::string* error) {
    detail::CachedParagraph built;
    if (!build_text_paragraph({.font_directory = std::string(requested_font_directory),
                               .runs = runs},
                              built, error)) {
        return false;
    }
    metrics = built.metrics;
    return true;
}

bool SkiaDawnSurface::measure_text(
    const std::vector<TextRun>& runs,
    const TextMeasureOptions& options,
    TextLayoutMetrics& metrics,
    std::string_view requested_font_directory,
    std::string* error) {
    detail::CachedParagraph built;
    if (!build_text_paragraph({.font_directory = std::string(requested_font_directory),
                               .runs = runs,
                               .layout = options.layout,
                               .width = options.layout ? options.width : 0.0F,
                               .missing_glyph_box = draws_missing_glyph_box(options.scene_version)},
                              built, error)) {
        return false;
    }
    metrics = {.metrics = built.metrics, .lines = options.layout ? built.line_count : 1U};
    return true;
}

bool SkiaDawnSurface::render(const Scene& scene, std::string* error) {
    return impl_->render(scene, error);
}

bool SkiaDawnSurface::render_incremental(const Scene& scene, std::string* error) {
    return impl_->render_incremental(scene, error);
}

bool SkiaDawnSurface::render(
    const Scene& scene, const DamageRegion& damage, std::string* error) {
    return impl_->render(scene, damage, error);
}

void SkiaDawnSurface::invalidate(InvalidationReason reason, std::string_view node_id) {
    impl_->invalidate(reason, node_id);
}

FrameStats SkiaDawnSurface::frame_stats() const {
    return impl_->frame_stats();
}

void SkiaDawnSurface::set_damage_overlay(bool enabled) noexcept {
    impl_->set_damage_overlay(enabled);
}

bool SkiaDawnSurface::damage_overlay() const noexcept {
    return impl_->damage_overlay();
}

void SkiaDawnSurface::set_layer_cache_policy(const LayerCachePolicy& policy) {
    impl_->set_layer_cache_policy(policy);
}

LayerCacheStats SkiaDawnSurface::layer_cache_stats() const {
    return impl_->layer_cache_stats();
}

bool SkiaDawnSurfaceTestAccess::capture_effect_passes(SkiaDawnSurface& surface,
                                                      const Scene& scene,
                                                      std::string_view node_id,
                                                      std::vector<EffectPassCapture>& passes,
                                                      std::string* error) {
    return surface.impl_->capture_effect_passes(scene, node_id, passes, error);
}

void SkiaDawnSurfaceTestAccess::set_damage_model_version(SkiaDawnSurface& surface,
                                                         std::uint32_t version) noexcept {
    surface.impl_->set_damage_model_version(version);
}

std::vector<PixelRect> SkiaDawnSurfaceTestAccess::damage_overlay_rects(
    const SkiaDawnSurface& surface) {
    return surface.impl_->test_overlay_rects();
}

std::uint64_t SkiaDawnSurfaceTestAccess::damage_overlay_presented(
    const SkiaDawnSurface& surface) noexcept {
    return surface.impl_->test_overlay_presented();
}

bool SkiaDawnSurfaceTestAccess::serves_partial_redraw(const SkiaDawnSurface& surface,
                                                      std::uint32_t version) noexcept {
    return surface.impl_->test_serves_partial_redraw(version);
}

void SkiaDawnSurface::set_cache_budgets(const RenderCacheBudgets& budgets) {
    impl_->set_cache_budgets(budgets);
}

RenderCacheBudgets SkiaDawnSurface::cache_budgets() const {
    return impl_->cache_budgets();
}

RenderTelemetry SkiaDawnSurface::telemetry() const {
    return impl_->telemetry();
}

bool SkiaDawnSurface::finish(std::string* error) {
    return impl_->finish(error);
}

void SkiaDawnSurface::simulate_device_loss() {
    impl_->simulate_device_loss();
}

bool SkiaDawnSurface::resize(
    std::uint32_t width, std::uint32_t height, float scale, std::string* error) {
    return impl_->resize(width, height, scale, error);
}

bool SkiaDawnSurface::capture_png(
    std::vector<std::uint8_t>& png, std::string* error) {
    return impl_->capture_png(png, error);
}

bool SkiaDawnSurface::capture_rgba(
    std::vector<std::uint8_t>& rgba,
    std::uint32_t& pixel_width,
    std::uint32_t& pixel_height,
    std::string* error) {
    return impl_->capture_rgba(rgba, pixel_width, pixel_height, error);
}

const GpuEvidence& SkiaDawnSurface::evidence() const noexcept {
    return impl_->evidence();
}

namespace testing {

void unbound_plot_layers_for_scale(std::vector<PaintCommand>& commands, float scale) {
    unbound_plot_layers(commands, scale);
}

void set_partial_redraw_rules(const PartialRedrawRules& rules) noexcept {
    enclose_paths = rules.enclose_paths;
    enclose_own_layers = rules.enclose_own_layers;
    enclose_interpolated_fills = rules.enclose_interpolated_fills;
    enclose_images = rules.enclose_images;
    enclose_clips = rules.enclose_clips;
    enclose_group_layers = rules.enclose_group_layers;
    enclose_vector_assets = rules.enclose_vector_assets;
    enclose_effects = rules.enclose_effects;
    enclose_backdrops = rules.enclose_backdrops;
}

PartialRedrawRules partial_redraw_rules() noexcept {
    return {.enclose_paths = enclose_paths,
            .enclose_own_layers = enclose_own_layers,
            .enclose_interpolated_fills = enclose_interpolated_fills,
            .enclose_images = enclose_images,
            .enclose_clips = enclose_clips,
            .enclose_group_layers = enclose_group_layers,
            .enclose_vector_assets = enclose_vector_assets,
            .enclose_effects = enclose_effects,
            .enclose_backdrops = enclose_backdrops};
}

void set_rectangle_batching(bool enabled) noexcept { rectangle_batching = enabled; }

bool rectangle_batching_enabled() noexcept { return rectangle_batching; }

RectangleBatchCounters rectangle_batch_counters() noexcept {
    return {.batches = rectangle_batches.load(), .rectangles = rectangle_batch_commands.load()};
}

void set_internal_sample_count(std::uint32_t count) noexcept { internal_samples = count; }

void set_recovery_clock(RecoveryClock clock) noexcept { recovery_clock = clock; }

void fail_device_recreations(std::uint32_t count) noexcept { failing_recreations = count; }

void lose_recreated_devices(std::uint32_t count) noexcept { losing_recreations = count; }

void fail_device_requests(std::uint32_t count) noexcept { failing_device_requests = count; }

void fail_plot_draws(std::uint32_t count) noexcept { failing_plot_draws = count; }

void fail_surface_rebuilds(std::uint32_t count) noexcept { failing_rebuilds = count; }

void lose_device_during_frames(std::uint32_t count) noexcept { losing_frames = count; }

void invalidate_submits(std::uint32_t count) noexcept { invalid_submits = count; }

const void* renderer_material_registry() noexcept { return &MaterialRegistry::shared(); }

UncapturedErrors uncaptured_errors_reported() {
    const std::lock_guard lock(uncaptured_errors_mutex);
    return uncaptured_errors;
}

#if SK_MILESTONE >= 160
void oom_during_submits(std::uint32_t count) noexcept { ooming_submits = count; }

void oom_during_effect_allocations(std::uint32_t count) noexcept {
    ooming_effect_layers = count;
}
#endif

std::uint32_t internal_sample_count() noexcept { return internal_samples; }

}  // namespace testing

std::vector<LoweringDiagnostic> skia_missing_glyph_diagnostics(const Scene& scene,
                                                              std::string_view font_directory) {
    return missing_glyph_diagnostics(scene, font_directory);
}

const std::vector<LoweringDiagnostic>& SkiaDawnSurface::diagnostics() const noexcept {
    return impl_->diagnostics();
}

}  // namespace vellum::graphics
