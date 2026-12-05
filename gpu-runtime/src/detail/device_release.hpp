#pragma once

// Releasing a Dawn device costs tens of milliseconds: its destructor joins
// Dawn's worker threads. A plug-in editor drops its surface when the host
// closes the editor, on the host's main thread, so the release runs on a serial
// background queue instead. See DawnGpuSurface::~DawnGpuSurface for the order
// of what is released on the calling thread first.

#include <cstdint>
#include <functional>

namespace gpu_runtime::detail {

// Runs `release` on the device-release queue. Releases run one at a time, in
// the order they were handed over. During process exit a release is skipped:
// Dawn's statics may already be gone, and the operating system reclaims the
// device anyway.
void release_device_in_background(std::function<void()> release);

struct DeviceReleaseStats final {
    std::uint64_t handed_over = 0;
    std::uint64_t completed = 0;
    std::uint64_t skipped_at_exit = 0;
};

DeviceReleaseStats device_release_stats() noexcept;

// Blocks until every release handed over so far has finished. Tests only.
void wait_for_device_releases();

}  // namespace gpu_runtime::detail
