#pragma once

// State the unload test's host owns and passes to the module, so the host can
// read it after the module is gone. The release parks in `wait_for_gate`, a
// host function, and the host unloads the module only once it has parked, so
// a release the module failed to drain never runs unmapped module code while
// it waits.

#include <atomic>

struct DeviceReleaseUnloadProbe final {
    std::atomic<bool> parked{false};
    std::atomic<bool> gate{false};
    std::atomic<int> released{0};
    std::atomic<int> captures_destroyed{0};
    void (*wait_for_gate)(DeviceReleaseUnloadProbe*) = nullptr;
};
