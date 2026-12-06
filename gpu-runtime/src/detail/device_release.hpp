#pragma once

// Releasing a Dawn device costs tens of milliseconds: its destructor joins
// Dawn's worker threads. A plug-in editor drops its surface when the host
// closes the editor, on the host's main thread, so the release runs on a serial
// background queue instead. See DawnGpuSurface::~DawnGpuSurface for the order
// of what is released on the calling thread first.
//
// Lifetime. gpu-runtime is linked statically into each plug-in image, so the
// queued work (the release function and the destructors of what it captured)
// is code in that image. A host may unload the image right after closing the
// editor. The image therefore drains the queue before it goes: a static object
// created on the first handoff shuts the queue down in its destructor, which
// runs at dlclose and at process exit. It is created after any Dawn state the
// releases use, so it is destroyed, and drains, before that state.
//
// Shutdown and handoff are serialized by one lock. A handoff checks for
// shutdown and submits to the queue while holding it, and shutdown marks the
// queue closed while holding it before draining. So every handoff either
// reaches the queue before the drain starts, and the drain waits for it, or
// sees the queue closed and runs on the calling thread.

#include <cstddef>
#include <cstdint>
#include <functional>

namespace gpu_runtime::detail {

// At most this many releases wait on the queue. A handoff beyond it runs on
// the calling thread, so a burst of closes cannot keep an unbounded number of
// devices alive after their editors are gone.
inline constexpr std::size_t kMaxPendingDeviceReleases = 4;

// Runs `release` on the device-release queue: one at a time, in the order
// handed over. Runs it on the calling thread when the queue is full or shut
// down.
void release_device_in_background(std::function<void()> release);

struct DeviceReleaseStats final {
    std::uint64_t handed_over = 0;  // queued for the background
    std::uint64_t inline_released = 0;  // run on the calling thread instead
    std::uint64_t completed = 0;  // background releases finished
    std::uint64_t peak_pending = 0;
};

DeviceReleaseStats device_release_stats() noexcept;

// Blocks until every release handed over so far has finished. Returns at once
// after shutdown, which has already drained the queue.
void wait_for_device_releases();

#if defined(GPU_RUNTIME_DEVICE_RELEASE_TEST_HOOKS)
// Test builds only. Each hook, when set, is called with `context`.
struct DeviceReleaseTestHooks final {
    void* context = nullptr;
    // A handoff holds the admission lock and has seen the queue open; it has
    // not submitted yet.
    void (*handoff_admitted)(void*) = nullptr;
    // Shutdown found the admission lock held and is about to wait for it.
    void (*shutdown_waiting_for_admission)(void*) = nullptr;
    // Shutdown has closed the queue and is about to drain it.
    void (*drain_starting)(void*) = nullptr;
};

void set_device_release_test_hooks(const DeviceReleaseTestHooks& hooks);

// Shuts the queue down as unloading the image does. Idempotent.
void shut_down_device_release_queue_for_test();

// Closes the queue at shutdown without draining it, so a test can show what
// the drain prevents.
void disable_device_release_drain_for_test();
#endif

}  // namespace gpu_runtime::detail
