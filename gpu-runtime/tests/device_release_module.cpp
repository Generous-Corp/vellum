// A loadable module that links gpu-runtime statically, as a plug-in does. It
// hands one release to its device-release queue; the code that release runs,
// and the destructor of what it captures, live in this module. The release
// waits until the queue's drain starts, so it is still outstanding when the
// host unloads the module.

#include "detail/device_release.hpp"
#include "device_release_unload_probe.hpp"

#include <memory>

namespace {

// Counts its destruction in host-owned state.
struct CaptureWitness final {
    explicit CaptureWitness(DeviceReleaseUnloadProbe* probe) : probe(probe) {}
    ~CaptureWitness() { probe->captures_destroyed.fetch_add(1); }
    CaptureWitness(const CaptureWitness&) = delete;
    CaptureWitness& operator=(const CaptureWitness&) = delete;
    DeviceReleaseUnloadProbe* probe;
};

void open_gate(void* context) {
    auto* probe = static_cast<DeviceReleaseUnloadProbe*>(context);
    probe->gate.store(true);
    probe->gate.notify_all();
}

}  // namespace

extern "C" __attribute__((visibility("default"))) void device_release_module_hand_over(
    DeviceReleaseUnloadProbe* probe, int disable_drain) {
    if (disable_drain) gpu_runtime::detail::disable_device_release_drain_for_test();
    gpu_runtime::detail::DeviceReleaseTestHooks hooks;
    hooks.context = probe;
    hooks.drain_starting = open_gate;
    gpu_runtime::detail::set_device_release_test_hooks(hooks);
    auto witness = std::make_shared<CaptureWitness>(probe);
    gpu_runtime::detail::release_device_in_background([probe, witness = std::move(witness)] {
        probe->wait_for_gate(probe);
        probe->released.fetch_add(1);
    });
}
