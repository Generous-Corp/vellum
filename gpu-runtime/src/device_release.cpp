#include "detail/device_release.hpp"

#include <atomic>
#include <mutex>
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

// Serializes every handoff's check-and-submit with the queue's shutdown.
// Constant-initialized, so it outlives the function-local queue below, whose
// destructor takes it.
std::mutex g_admission;

#if defined(GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS)
DeviceReleaseTestHooks g_hooks;
bool g_drain_disabled = false;

void call_hook(void (*hook)(void*)) {
    if (hook) hook(g_hooks.context);
}
#endif

#if defined(__APPLE__)
// Owns the queue for this image. Its destructor runs when the image unloads
// (dlclose) or the process exits and shuts the queue down, so no queued work
// outlives the code it runs.
class ReleaseQueue final {
  public:
    ReleaseQueue()
        : queue_(dispatch_queue_create(
              "gpu-runtime.device-release",
              dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_UTILITY, 0))) {}
    ~ReleaseQueue() { shut_down(); }
    ReleaseQueue(const ReleaseQueue&) = delete;
    ReleaseQueue& operator=(const ReleaseQueue&) = delete;

    // Closes the queue to new handoffs, then waits for every release already
    // on it. A handoff that holds the admission lock finishes submitting
    // first, so the drain waits for its release too.
    void shut_down() {
        {
            std::unique_lock<std::mutex> lock(g_admission, std::defer_lock);
#if defined(GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS)
            if (!lock.try_lock()) {
                call_hook(g_hooks.shutdown_waiting_for_admission);
                lock.lock();
            }
#else
            lock.lock();
#endif
            if (closed_) return;
            closed_ = true;
        }
#if defined(GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS)
        if (g_drain_disabled) return;
        call_hook(g_hooks.drain_starting);
#endif
        dispatch_sync_f(queue_, nullptr, [](void*) {});
        dispatch_release(queue_);
        queue_ = nullptr;
    }

    // Both require the admission lock. The queue is valid while not closed.
    bool closed() const { return closed_; }
    dispatch_queue_t get() const { return queue_; }

  private:
    dispatch_queue_t queue_;
    bool closed_ = false;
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

void run_job(void* context) {
    auto* owned = static_cast<std::function<void()>*>(context);
    (*owned)();
    // The captures are destroyed here, on the queue, while the image is
    // still loaded: the drain at unload waits for this.
    delete owned;
    g_pending.fetch_sub(1, std::memory_order_acq_rel);
    g_completed.fetch_add(1, std::memory_order_release);
}

// Submits `release` unless the queue is closed or full. Returns whether it did.
bool submit(ReleaseQueue& queue, std::function<void()>& release) {
    const std::lock_guard<std::mutex> lock(g_admission);
    if (queue.closed()) return false;
#if defined(GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS)
    call_hook(g_hooks.handoff_admitted);
#endif
    const std::uint64_t pending = g_pending.fetch_add(1, std::memory_order_acq_rel) + 1;
    if (pending > kMaxPendingDeviceReleases) {
        g_pending.fetch_sub(1, std::memory_order_acq_rel);
        return false;
    }
    note_peak(pending);
    g_handed_over.fetch_add(1, std::memory_order_relaxed);
    dispatch_async_f(queue.get(), new std::function<void()>(std::move(release)), run_job);
    return true;
}
#endif

void release_inline(std::function<void()>& release) {
    g_inline_released.fetch_add(1, std::memory_order_relaxed);
    release();
}

}  // namespace

void release_device_in_background(std::function<void()> release) {
#if defined(__APPLE__)
    // An inline release tears a device down, so it runs outside the lock.
    if (submit(release_queue(), release)) return;
#endif
    release_inline(release);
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
    ReleaseQueue& queue = release_queue();
    dispatch_queue_t target = nullptr;
    {
        const std::lock_guard<std::mutex> lock(g_admission);
        if (queue.closed()) return;
        target = queue.get();
        dispatch_retain(target);
    }
    dispatch_sync_f(target, nullptr, [](void*) {});
    dispatch_release(target);
#endif
}

#if defined(GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS)
void set_device_release_test_hooks(const DeviceReleaseTestHooks& hooks) {
    g_hooks = hooks;
}

void shut_down_device_release_queue_for_test() {
#if defined(__APPLE__)
    release_queue().shut_down();
#endif
}

void disable_device_release_drain_for_test() {
    g_drain_disabled = true;
}
#endif

}  // namespace gpu_runtime::detail
