// A host that closes an editor and unloads the plug-in at once must not unload
// it with the plug-in's device release still queued: dlclose returns only
// after the release and the destruction of what it captured. A process that
// exits with a release queued finishes it first.
//
// Each release waits on a gate that opens when the queue's drain starts, so it
// is outstanding at unload or exit whatever the scheduling. The host unloads
// once the release is parked at the gate and reads host-owned counters the
// moment dlclose returns.
//
//   device_release_unload_test unload <module>           drain on: finished at dlclose
//   device_release_unload_test unload-no-drain <module>  drain off: outstanding at dlclose (control)
//   device_release_unload_test exit                      finishes the release before exiting
//   device_release_unload_test exit-no-drain             exits before it (control)

#include "detail/device_release.hpp"
#include "device_release_unload_probe.hpp"

#include <dlfcn.h>
#include <unistd.h>

#include <cstdio>
#include <cstring>
#include <memory>

namespace {

// Host-owned, so it outlives the module.
DeviceReleaseUnloadProbe g_probe;

void wait_for_gate(DeviceReleaseUnloadProbe* probe) {
    probe->parked.store(true);
    probe->parked.notify_all();
    probe->gate.wait(false);
}

int unload(const char* path, bool disable_drain) {
    void* module = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!module) {
        std::fprintf(stderr, "FAIL: dlopen %s: %s\n", path, dlerror());
        return 2;
    }
    using HandOver = void (*)(DeviceReleaseUnloadProbe*, int);
    auto hand_over = reinterpret_cast<HandOver>(dlsym(module, "device_release_module_hand_over"));
    if (!hand_over) {
        std::fprintf(stderr, "FAIL: no hand-over entry point\n");
        return 2;
    }
    g_probe.wait_for_gate = wait_for_gate;
    hand_over(&g_probe, disable_drain ? 1 : 0);
    // Wait until the release runs host code only, so unloading cannot pull
    // module code out from under it before it reaches the gate.
    g_probe.parked.wait(false);
    if (g_probe.released.load() != 0 || g_probe.captures_destroyed.load() != 0) {
        std::fprintf(stderr, "FAIL: the release finished before the module was unloaded\n");
        return 1;
    }
    // The host closes the editor and unloads the plug-in right away.
    if (dlclose(module) != 0) {
        std::fprintf(stderr, "FAIL: dlclose: %s\n", dlerror());
        return 2;
    }
    const int released = g_probe.released.load();
    const int destroyed = g_probe.captures_destroyed.load();
    if (disable_drain) {
        // The release is parked in host code, so leaving now never runs the
        // unloaded module's code.
        if (released == 0 && destroyed == 0) {
            std::printf("CONTROL dlclose returned with the release outstanding\n");
            std::fflush(stdout);
            _exit(0);
        }
        std::fprintf(stderr, "FAIL: the release finished without a drain\n");
        std::fflush(stderr);
        _exit(1);
    }
    int failures = 0;
    if (released != 1) {
        std::fprintf(stderr, "FAIL: dlclose returned before the queued release ran\n");
        ++failures;
    }
    if (destroyed != 1) {
        std::fprintf(stderr, "FAIL: dlclose returned before the release's captures were destroyed\n");
        ++failures;
    }
    if (failures != 0) return 1;
    std::printf("PASS release and its captures finished before dlclose returned\n");
    return 0;
}

struct ExitWitness final {
    ~ExitWitness() {
        std::printf("captures destroyed before exit\n");
        std::fflush(stdout);
    }
};

void open_gate(void* context) {
    auto* probe = static_cast<DeviceReleaseUnloadProbe*>(context);
    probe->gate.store(true);
    probe->gate.notify_all();
}

int exit_with_release_queued(bool disable_drain) {
    if (disable_drain) gpu_runtime::detail::disable_device_release_drain_for_test();
    gpu_runtime::detail::DeviceReleaseTestHooks hooks;
    hooks.context = &g_probe;
    hooks.drain_starting = open_gate;
    gpu_runtime::detail::set_device_release_test_hooks(hooks);
    auto witness = std::make_shared<ExitWitness>();
    gpu_runtime::detail::release_device_in_background([witness = std::move(witness)] {
        wait_for_gate(&g_probe);
        std::printf("released before exit\n");
        std::fflush(stdout);
    });
    std::printf("returning with the release queued\n");
    std::fflush(stdout);
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc >= 3 && std::strcmp(argv[1], "unload") == 0) return unload(argv[2], false);
    if (argc >= 3 && std::strcmp(argv[1], "unload-no-drain") == 0) return unload(argv[2], true);
    if (argc >= 2 && std::strcmp(argv[1], "exit") == 0) return exit_with_release_queued(false);
    if (argc >= 2 && std::strcmp(argv[1], "exit-no-drain") == 0) return exit_with_release_queued(true);
    std::fprintf(stderr, "usage: %s unload|unload-no-drain <module> | exit|exit-no-drain\n", argv[0]);
    return 2;
}
