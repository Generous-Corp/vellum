#pragma once

#include <vellum/graphics/damage.hpp>
#include <vellum/graphics/layer_cache.hpp>
#include <vellum/graphics/lowering_diagnostic.hpp>
#include <vellum/graphics/render_telemetry.hpp>
#include <vellum/graphics/scene.hpp>

#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

namespace vellum::graphics {

struct GpuEvidence final {
    bool available = false;
    bool native_surface = false;
    bool fallback = false;
    std::string renderer;
    std::string backend;
    std::string adapter;
    std::string texture_format;
};

/// Why a frame repainted the whole retained surface instead of its damage.
enum class FullRepaintReason {
    /// The frame repainted only its damage.
    none,
    /// `render(scene)` always repaints the whole frame.
    full_render,
    /// No frame has been drawn into the retained surface yet.
    first_frame,
    /// `resize` recreated the retained surface.
    surface_recreated,
    /// The previous frame failed part way, so the retained surface is stale.
    previous_frame_failed,
    /// The scene's `scene_version` changed.
    scene_version,
    /// The scene's size or background changed.
    frame_changed,
    /// The host sent a `reload` invalidation.
    reload,
    /// The damage covered the whole frame: an invalidation without a node id
    /// or with an unknown one.
    full_damage,
    /// The damage reached the policy's full-repaint fraction.
    damage_threshold,
    /// The scene's frame does not cover the whole surface, so damage clipped
    /// to it could leave stale pixels.
    frame_mismatch,
    /// The scene's version is newer than `kDamageModelSceneVersion`.
    damage_model_version,
    /// A caller-supplied damage region was computed for a different frame
    /// size or scale than the surface's.
    damage_frame_mismatch,
    /// The Dawn device was lost and the surface was rebuilt on a new one.
    device_recovered,
};

[[nodiscard]] std::string_view to_string(FullRepaintReason reason) noexcept;

/// Telemetry for the most recent frame drawn into the retained surface.
struct FrameStats final {
    /// Frames drawn since the surface was created, counting this one.
    std::uint64_t frame = 0;
    bool full_repaint = false;
    FullRepaintReason full_repaint_reason = FullRepaintReason::none;
    /// Damaged device pixels after clipping to the surface; the whole surface
    /// for a full repaint.
    std::int64_t damage_area_pixels = 0;
    std::int64_t frame_area_pixels = 0;
    double damage_fraction = 0.0;
    std::size_t damage_rects_before_coalescing = 0;
    std::size_t damage_rects_after_coalescing = 0;
    std::size_t paint_commands_total = 0;
    /// Distinct paint commands recorded this frame: those drawn because their
    /// paint extent met the damage, plus those recorded into layer images
    /// built this frame. Commands drawn from an existing layer image are not
    /// recorded, so a full repaint can record fewer than the total.
    std::size_t paint_commands_recorded = 0;
    /// Paint command draws into the retained surface, summed over every
    /// damage rectangle; drawing a layer image is not counted.
    std::size_t paint_command_draws = 0;
    /// The retained image was drawn into a native swapchain texture and presented.
    bool presented = false;
    /// CPU time spent recording and submitting the frame, including
    /// `present_wait_milliseconds`.
    double cpu_milliseconds = 0.0;
    /// CPU time spent waiting for the native swapchain texture.
    double present_wait_milliseconds = 0.0;
    /// GPU execution time of the frame's command buffer, once it has finished.
    /// Measured on Metal hardware only; elsewhere this stays unavailable.
    bool gpu_time_available = false;
    double gpu_milliseconds = 0.0;
    /// Device losses this surface has seen since it was created, one per lost
    /// device.
    std::uint64_t device_losses = 0;
    /// Times this surface has been rebuilt on a new device after a loss.
    std::uint64_t device_recoveries = 0;
};

/// Counters for a `SkiaDawnDevice`.
struct DeviceRecoveryStats final {
    /// The current device: 1 for the first, one more for each replacement.
    std::uint64_t generation = 0;
    /// Devices lost, each counted once however many surfaces saw it.
    std::uint64_t losses = 0;
    /// Devices created to replace a lost one.
    std::uint64_t recreations = 0;
    /// Recreation attempts that could not create a device.
    std::uint64_t failed_attempts = 0;
    /// Recreation gave up: the device stays lost and every render on it fails.
    bool terminal = false;
};

namespace detail {
class DawnDeviceCore;
}

/// A Dawn device that several `SkiaDawnSurface`s draw with.
///
/// When the device is lost, the first surface to render afterwards creates a
/// replacement and every other surface moves to it on its own next render, so
/// one loss creates one device. A failed recreation is retried with a growing
/// delay, at most once per render, and recovery stops after a fixed number of
/// attempts in a row. Surfaces sharing a device must render on one thread;
/// only a render on the thread that first rendered with the device recreates
/// it, and the Dawn loss callback, which may run on any thread, only records
/// the loss.
class SkiaDawnDevice final {
public:
    static std::shared_ptr<SkiaDawnDevice> create(std::string* error = nullptr);

    ~SkiaDawnDevice();
    SkiaDawnDevice(const SkiaDawnDevice&) = delete;
    SkiaDawnDevice& operator=(const SkiaDawnDevice&) = delete;

    [[nodiscard]] DeviceRecoveryStats recovery_stats() const;

private:
    friend class SkiaDawnSurface;
    explicit SkiaDawnDevice(std::shared_ptr<detail::DawnDeviceCore> core) noexcept;
    std::shared_ptr<detail::DawnDeviceCore> core_;
};

struct TextMetrics final {
    float width = 0.0F;
    float ascent = 0.0F;
    float descent = 0.0F;
    float baseline = 0.0F;
};

/// A laid-out paragraph's metrics: `metrics.width` is its longest line and
/// `metrics.ascent` plus `metrics.descent` its height.
struct TextLayoutMetrics final {
    TextMetrics metrics;
    /// The lines the paragraph was laid out on.
    std::uint32_t lines = 1U;
};

/// How `SkiaDawnSurface::measure_text` lays a paragraph out, as a text node
/// of a scene of `scene_version` with `layout` and a box `width` wide draws it.
struct TextMeasureOptions final {
    /// Absent measures one unwrapped line, as a node without a layout draws.
    std::optional<TextLayout> layout;
    /// The width a laid-out paragraph wraps at; unused without `layout`.
    float width = 0.0F;
    /// Picks the missing-glyph policy (see `draws_missing_glyph_box`).
    std::uint32_t scene_version = kSceneVersion;
};

/// Skia Graphite rendering on a Dawn device.
///
/// `native_surface_handle` is platform-specific. It is a CAMetalLayer on macOS,
/// an HWND on Windows, an ANativeWindow on Android, or a pointer to X11NativeHandle
/// on Linux. Passing nullptr creates
/// an offscreen GPU target for deterministic capture. A requested native
/// surface never silently falls back to the offscreen target.
///
/// Every frame is drawn into a retained offscreen surface the size of the
/// target in device pixels. A native surface presents by drawing the retained
/// image into the swapchain texture; captures read the retained surface back,
/// through the swapchain when there is one.
///
/// Subtrees the `LayerCachePolicy` selects are drawn from cached Graphite
/// images on every render path. By default only faded groups are cached, and
/// their images composite exactly as an uncached group layer, so output does
/// not depend on caching. The opt-in static and expensive triggers can differ
/// from drawing the commands directly where translucent or antialiased paint
/// overlaps, and apply only to scenes that always repaint fully.
/// Shaped text paragraphs, gradient shaders, and the textures uploaded from
/// mesh textures and image assets are cached across frames under
/// `RenderCacheBudgets`. Each cache is keyed on every input that affects its
/// pixels, so output never depends on what is cached, given that mesh
/// textures and image assets are not mutated once a scene references them. A resize that has settled drops the entries no frame has used
/// since the resize, and a device loss drops everything.
///
/// A lost Dawn device is released as soon as the surface sees the loss. The
/// next render recreates the device (see `SkiaDawnDevice`), rebuilds the
/// Graphite context, the retained surface and the native surface's
/// configuration, and repaints the whole frame; caches and layer images fill
/// again as frames draw. Until a render recovers, captures and `finish` fail.
class SkiaDawnSurface final {
public:
    struct Config final {
        std::uint32_t width = 800;
        std::uint32_t height = 600;
        float scale = 1.0F;
        struct X11NativeHandle final {
            void* display = nullptr;
            unsigned long window = 0;
        };
        void* native_surface_handle = nullptr;
        bool vsync = true;
        /// Optional override for packaged font assets. An empty value resolves
        /// the configured install data directory relative to the GPU library,
        /// or the native app's bundle-local `Resources/vellum/fonts` directory.
        std::string font_directory;
        /// Outlines each presented frame's damage rectangles on top of the
        /// image the screen shows (see `set_damage_overlay`). The environment
        /// variable `VELLUM_DAMAGE_OVERLAY=1` turns it on for a surface whose
        /// configuration leaves it off.
        bool damage_overlay = false;
    };

    static std::unique_ptr<SkiaDawnSurface> create(
        const Config& config, std::string* error = nullptr);
    /// Creates a surface that draws with `device`, shared with every other
    /// surface created with it. A null `device` gives the surface its own, as
    /// `create` does.
    static std::unique_ptr<SkiaDawnSurface> create_with_device(
        const Config& config, std::shared_ptr<SkiaDawnDevice> device,
        std::string* error = nullptr);
    /// Measures `runs` as one unwrapped line, drawing a character no packaged
    /// face covers as `?`, the way a text node of a scene before version 13
    /// is drawn.
    [[nodiscard]] static bool measure_text(
        const std::vector<TextRun>& runs,
        TextMetrics& metrics,
        std::string_view font_directory = {},
        std::string* error = nullptr);
    /// Measures `runs` the way a text node laid out as `options` describes is
    /// drawn.
    [[nodiscard]] static bool measure_text(
        const std::vector<TextRun>& runs,
        const TextMeasureOptions& options,
        TextLayoutMetrics& metrics,
        std::string_view font_directory = {},
        std::string* error = nullptr);

    /// Decodes a PNG into an `ImageAsset` named by the SHA-256 of `encoded`,
    /// the DesignIR content-hash convention. When `expected_content_hash` is
    /// not empty it must name the same digest, bare or prefixed, or decoding
    /// fails, so a mislabelled asset never reaches a scene. Texels are taken
    /// as stored, without colour management. Input over
    /// `kMaxEncodedImageBytes`, and a header whose dimensions do not fit
    /// `kMaxImageDimension` and `kMaxImageBytes`, are refused before the bytes
    /// are hashed or a codec is built.
    [[nodiscard]] static std::shared_ptr<const ImageAsset> decode_image_asset(
        std::span<const std::uint8_t> encoded, std::string_view expected_content_hash = {},
        std::string* error = nullptr);

    ~SkiaDawnSurface();
    SkiaDawnSurface(SkiaDawnSurface&&) noexcept;
    SkiaDawnSurface& operator=(SkiaDawnSurface&&) noexcept;
    SkiaDawnSurface(const SkiaDawnSurface&) = delete;
    SkiaDawnSurface& operator=(const SkiaDawnSurface&) = delete;

    /// Draws `scene`. A scene whose version fails `scene_version_is_supported`
    /// or that contains a node kind outside `is_known_kind` is refused before
    /// any drawing; the surface stays usable and a capture still returns the
    /// last frame that rendered successfully.
    ///
    /// A frame fails when Dawn reports a validation or internal error while it
    /// is submitted or presented, since Dawn then drops its work. Dawn reports
    /// these during the call. One that arrives later is logged, and fails the
    /// frame being submitted when it arrives, if any.
    [[nodiscard]] bool render(const Scene& scene, std::string* error = nullptr);

    /// Draws `scene`, repainting only what changed since the previous frame
    /// plus anything named by `invalidate`. The surface's `DamageTracker`
    /// diffs the scenes; within each damage rectangle the background is
    /// cleared and only paint commands whose paint extent meets it are drawn,
    /// leaving the rest of the retained image untouched. The first frame, a
    /// resize, a failed previous frame, a scene version, size or background
    /// change, a `reload`, whole-frame damage and a scene version newer than
    /// `kDamageModelSceneVersion` repaint everything. The output is
    /// byte-identical to `render(scene)`: a scene partial redraw serves
    /// caches only images that composite exactly (see `LayerPlanOptions`).
    /// With `LayerCachePolicy::allow_inexact`, a scene that always repaints
    /// fully can depend on what the surface has cached.
    [[nodiscard]] bool render_incremental(const Scene& scene, std::string* error = nullptr);

    /// Draws `scene`, repainting `damage` (device pixels, clipped to the
    /// surface) plus any host invalidations pending since the last frame,
    /// under the same full-repaint rules as `render_incremental`. An empty
    /// region (`DamageRegion{}`) with nothing pending presents the retained
    /// image unchanged. A region whose frame differs from
    /// `frame_rect(scene, scale)` repaints the whole frame. The caller is
    /// responsible for `damage` covering every scene change.
    [[nodiscard]] bool render(const Scene& scene, const DamageRegion& damage,
                              std::string* error = nullptr);

    /// Records a host `invalidate` for the next `render_incremental`: `reload`
    /// repaints the frame, a node id repaints that node's subtree, and any
    /// other reason without a node id repaints the frame.
    void invalidate(InvalidationReason reason, std::string_view node_id = {});

    /// Telemetry for the most recent frame; the GPU time fills in once that
    /// frame has finished on the GPU (see `finish`).
    [[nodiscard]] FrameStats frame_stats() const;

    /// Replaces the layer-cache policy (see `LayerCachePolicy`) and drops
    /// every cached image. Caching is on by default.
    void set_layer_cache_policy(const LayerCachePolicy& policy);

    /// Layer-cache telemetry for the most recent frame.
    [[nodiscard]] LayerCacheStats layer_cache_stats() const;

    /// Turns the damage overlay on or off from the next frame. When on, the
    /// presented image, and a capture of it, carries a translucent outline
    /// around each damage rectangle of the frame that produced it, in a
    /// different colour for a full repaint. The outlines are drawn after the
    /// retained surface is complete, into the swapchain texture or a
    /// capture's scratch copy, so the retained surface, the damage tracker and
    /// every layer cache see exactly what they see with the overlay off.
    void set_damage_overlay(bool enabled) noexcept;
    [[nodiscard]] bool damage_overlay() const noexcept;

    /// Waits until every frame submitted so far has finished on the GPU.
    [[nodiscard]] bool finish(std::string* error = nullptr);

    /// Forces the surface's Dawn device lost, for tests. Captures and `finish`
    /// fail until a render recreates the device; a shared device is lost for
    /// every surface on it.
    void simulate_device_loss();
    [[nodiscard]] bool resize(
        std::uint32_t width, std::uint32_t height, float scale,
        std::string* error = nullptr);
    [[nodiscard]] bool capture_png(
        std::vector<std::uint8_t>& png, std::string* error = nullptr);
    [[nodiscard]] bool capture_rgba(
        std::vector<std::uint8_t>& rgba,
        std::uint32_t& pixel_width,
        std::uint32_t& pixel_height,
        std::string* error = nullptr);
    [[nodiscard]] const GpuEvidence& evidence() const noexcept;

    /// What the most recent `render` call lost, from
    /// `scene_loss_diagnostics`: for a drawn scene, a warning for each image
    /// drawn as `kMissingImagePlaceholder` or with nothing of its source to
    /// show; for a refused scene, only the refusal: its version error, or a
    /// `kInvalidImageCode` error for an undrawable image or image table.
    /// Other refusals leave it empty and report through `error`.
    [[nodiscard]] const std::vector<LoweringDiagnostic>& diagnostics() const noexcept;

    /// Replaces the cache budgets, dropping the least recently used entries
    /// that no longer fit. A zero budget turns that cache off.
    void set_cache_budgets(const RenderCacheBudgets& budgets);
    [[nodiscard]] RenderCacheBudgets cache_budgets() const;

    /// Damage, layer, cache and GPU-time telemetry for the most recent frame;
    /// the GPU time fills in once that frame has finished on the GPU.
    [[nodiscard]] RenderTelemetry telemetry() const;

private:
    friend struct SkiaDawnSurfaceTestAccess;
    class Impl;
    explicit SkiaDawnSurface(std::unique_ptr<Impl> impl) noexcept;
    std::unique_ptr<Impl> impl_;
};

}  // namespace vellum::graphics
