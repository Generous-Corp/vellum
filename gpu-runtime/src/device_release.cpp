#include "detail/device_release.hpp"

#include <atomic>
#include <cstdlib>
#include <utility>

#if defined(__APPLE__)
#include <dispatch/dispatch.h>
#endif

namespace gpu_runtime::detail {
namespace {

std::atomic<std::uint64_t> g_handed_over{0};
std::atomic<std::uint64_t> g_completed{0};
std::atomic<std::uint64_t> g_skipped_at_exit{0};
std::atomic<bool> g_exiting{false};

void note_exit() { g_exiting.store(true, std::memory_order_release); }

#if defined(__APPLE__)
dispatch_queue_t release_queue() {
    static dispatch_queue_t queue = [] {
        std::atexit(note_exit);
        return dispatch_queue_create(
            "gpu-runtime.device-release",
            dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0));
    }();
    return queue;
}
#endif

void run_release(const std::function<void()>& release) {
    if (g_exiting.load(std::memory_order_acquire)) {
        g_skipped_at_exit.fetch_add(1, std::memory_order_relaxed);
    } else {
        release();
    }
    g_completed.fetch_add(1, std::memory_order_release);
}

}  // namespace

void release_device_in_background(std::function<void()> release) {
    g_handed_over.fetch_add(1, std::memory_order_relaxed);
#if defined(__APPLE__)
    auto* owned = new std::function<void()>(std::move(release));
    dispatch_async_f(release_queue(), owned, [](void* context) {
        auto* job = static_cast<std::function<void()>*>(context);
        run_release(*job);
        delete job;
    });
#else
    // No background queue elsewhere yet: release inline, as before.
    run_release(release);
#endif
}

DeviceReleaseStats device_release_stats() noexcept {
    DeviceReleaseStats stats;
    stats.handed_over = g_handed_over.load(std::memory_order_relaxed);
    stats.completed = g_completed.load(std::memory_order_acquire);
    stats.skipped_at_exit = g_skipped_at_exit.load(std::memory_order_relaxed);
    return stats;
}

void wait_for_device_releases() {
#if defined(__APPLE__)
    dispatch_sync_f(release_queue(), nullptr, [](void*) {});
#endif
}

}  // namespace gpu_runtime::detail
