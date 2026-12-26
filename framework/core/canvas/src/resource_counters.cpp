#include <vellum/canvas/resource_counters.hpp>

#include <atomic>

namespace vellum::canvas {

// The SDK hides inline symbols. Keeping the atomics and both sides of each
// observation here prevents an executable from reading its own empty copy.
// These counters publish totals only, so relaxed operations suffice.
namespace {
std::atomic<std::uint64_t> image_decodes{0};
std::atomic<std::uint64_t> gpu_uploads{0};
std::atomic<std::uint64_t> paragraph_builds{0};
std::atomic<std::uint64_t> scene_records{0};
std::atomic<std::uint64_t> scene_replays{0};
std::atomic<std::uint64_t> platform_font_managers{0};
std::atomic<std::uint64_t> bundled_typeface_caches{0};
std::atomic<std::uint64_t> text_unicode_initializations{0};
} // namespace

ResourceCounters resource_counters() noexcept {
    constexpr auto relaxed = std::memory_order_relaxed;
    return {image_decodes.load(relaxed), gpu_uploads.load(relaxed),
            paragraph_builds.load(relaxed), scene_records.load(relaxed),
            scene_replays.load(relaxed),
            platform_font_managers.load(relaxed),
            bundled_typeface_caches.load(relaxed),
            text_unicode_initializations.load(relaxed)};
}

void note_image_decode() noexcept {
    image_decodes.fetch_add(1, std::memory_order_relaxed);
}
void note_gpu_upload() noexcept {
    gpu_uploads.fetch_add(1, std::memory_order_relaxed);
}
void note_paragraph_build() noexcept {
    paragraph_builds.fetch_add(1, std::memory_order_relaxed);
}
void note_scene_record() noexcept {
    scene_records.fetch_add(1, std::memory_order_relaxed);
}
void note_scene_replay() noexcept {
    scene_replays.fetch_add(1, std::memory_order_relaxed);
}

void note_platform_font_manager() noexcept {
    platform_font_managers.fetch_add(1, std::memory_order_relaxed);
}
void note_bundled_typeface_cache() noexcept {
    bundled_typeface_caches.fetch_add(1, std::memory_order_relaxed);
}
void note_text_unicode_initialization() noexcept {
    text_unicode_initializations.fetch_add(1, std::memory_order_relaxed);
}

} // namespace vellum::canvas
