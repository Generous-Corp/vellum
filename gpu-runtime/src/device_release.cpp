#include "detail/device_release.hpp"

#include <atomic>
#include <utility>

#if defined(__APPLE__)
#include <dispatch/dispatch.h>
#endif

namespace gpu_runtime::detail {
namespace {

std::atomic<std::uint64_t> g_handed_over{0};
std::atomic<std::uint64_t> g_inline_released{0};
std::atomic<std::uint64_t> g_completed{0};
std::atomic<std::uint64_t> g_pending{0};
std::atomic<std::uint64_t> g_peak_pending{0};
std::atomic<bool> g_unloading{false};
std::atomic<bool> g_drain_disabled{false};

#if defined(__APPLE__)
// Owns the queue for this image. Its destructor runs when the image unloads
// (dlclose) or the process exits, and waits for every queued release, so no
// queued work outlives the code it runs.
class ReleaseQueue final {
  public:
    ReleaseQueue()
        : queue_(dispatch_queue_create(
              "gpu-runtime.device-release",
              dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0))) {}
    ~ReleaseQueue() {
        g_unloading.store(true, std::memory_order_release);
        if (g_drain_disabled.load(std::memory_order_acquire)) return;
        dispatch_sync_f(queue_, nullptr, [](void*) {});
        dispatch_release(queue_);
    }
    ReleaseQueue(const ReleaseQueue&) = delete;
    ReleaseQueue& operator=(const ReleaseQueue&) = delete;
    dispatch_queue_t get() const { return queue_; }

  private:
    dispatch_queue_t queue_;
};

ReleaseQueue& release_queue() {
    // Created on first use, after the Dawn state the first released device
    // depends on, so it is destroyed (and drains) before that state.
    static ReleaseQueue queue;
    return queue;
}

void note_peak(std::uint64_t pending) {
    std::uint64_t peak = g_peak_pending.load(std::memory_order_relaxed);
    while (pending > peak &&
           !g_peak_pending.compare_exchange_weak(peak, pending, std::memory_order_relaxed)) {
    }
}
#endif

void release_inline(std::function<void()>& release) {
    g_inline_released.fetch_add(1, std::memory_order_relaxed);
    release();
}

}  // namespace

void release_device_in_background(std::function<void()> release) {
#if defined(__APPLE__)
    ReleaseQueue& queue = release_queue();
    if (g_unloading.load(std::memory_order_acquire)) {
        release_inline(release);
        return;
    }
    const std::uint64_t pending = g_pending.fetch_add(1, std::memory_order_acq_rel) + 1;
    if (pending > kMaxPendingDeviceReleases) {
        g_pending.fetch_sub(1, std::memory_order_acq_rel);
        release_inline(release);
        return;
    }
    note_peak(pending);
    g_handed_over.fetch_add(1, std::memory_order_relaxed);
    auto* job = new std::function<void()>(std::move(release));
    dispatch_async_f(queue.get(), job, [](void* context) {
        auto* owned = static_cast<std::function<void()>*>(context);
        (*owned)();
        // The captures are destroyed here, on the queue, while the image is
        // still loaded: the drain at unload waits for this.
        delete owned;
        g_pending.fetch_sub(1, std::memory_order_acq_rel);
        g_completed.fetch_add(1, std::memory_order_release);
    });
#else
    // No background queue elsewhere yet: release inline, as before.
    release_inline(release);
#endif
}

DeviceReleaseStats device_release_stats() noexcept {
    DeviceReleaseStats stats;
    stats.handed_over = g_handed_over.load(std::memory_order_relaxed);
    stats.inline_released = g_inline_released.load(std::memory_order_relaxed);
    stats.completed = g_completed.load(std::memory_order_acquire);
    stats.peak_pending = g_peak_pending.load(std::memory_order_relaxed);
    return stats;
}

void wait_for_device_releases() {
#if defined(__APPLE__)
    dispatch_sync_f(release_queue().get(), nullptr, [](void*) {});
#endif
}

void disable_device_release_drain_for_test() {
    g_drain_disabled.store(true, std::memory_order_release);
}

}  // namespace gpu_runtime::detail
