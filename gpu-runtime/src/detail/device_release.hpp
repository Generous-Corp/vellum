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
// created on the first handoff waits for every queued release in its
// destructor, which runs at dlclose and at process exit. It is created after
// any Dawn state the releases use, so it is destroyed, and drains, before that
// state. Work handed over after the drain started runs on the calling thread.

#include <cstddef>
#include <cstdint>
#include <functional>

namespace gpu_runtime::detail {

// At most this many releases wait on the queue. A handoff beyond it runs on
// the calling thread, so a burst of closes cannot keep an unbounded number of
// devices alive after their editors are gone.
inline constexpr std::size_t kMaxPendingDeviceReleases = 4;

// Runs `release` on the device-release queue: one at a time, in the order
// handed over. Runs it on the calling thread when the queue is full or the
// image is unloading.
void release_device_in_background(std::function<void()> release);

struct DeviceReleaseStats final {
    std::uint64_t handed_over = 0;  // queued for the background
    std::uint64_t inline_released = 0;  // run on the calling thread instead
    std::uint64_t completed = 0;  // background releases finished
    std::uint64_t peak_pending = 0;
};

DeviceReleaseStats device_release_stats() noexcept;

// Blocks until every release handed over so far has finished.
void wait_for_device_releases();

// Tests only: disables the drain at unload, so a test can show the crash the
// drain prevents.
void disable_device_release_drain_for_test();

}  // namespace gpu_runtime::detail
