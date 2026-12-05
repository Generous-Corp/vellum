// A host that closes an editor and unloads the plug-in at once must not crash
// on the plug-in's queued device release, and a process that exits with a
// release queued must finish it.
//
//   device_release_unload_test unload <module>           drain on: survives
//   device_release_unload_test unload-no-drain <module>  drain off: crashes (control)
//   device_release_unload_test exit                      prints the release before exiting
//   device_release_unload_test exit-no-drain             exits before it (control)

#include "detail/device_release.hpp"

#include <dlfcn.h>

#include <chrono>
#include <cstdio>
#include <cstring>
#include <thread>

namespace {

int unload(const char* path, bool disable_drain) {
    void* module = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!module) {
        std::fprintf(stderr, "FAIL: dlopen %s: %s\n", path, dlerror());
        return 2;
    }
    using HandOver = void (*)(int, int);
    auto hand_over = reinterpret_cast<HandOver>(dlsym(module, "device_release_module_hand_over"));
    if (!hand_over) {
        std::fprintf(stderr, "FAIL: no hand-over entry point\n");
        return 2;
    }
    hand_over(300, disable_drain ? 1 : 0);
    // The host closes the editor and unloads the plug-in right away.
    if (dlclose(module) != 0) {
        std::fprintf(stderr, "FAIL: dlclose: %s\n", dlerror());
        return 2;
    }
    // Give a release that outlived the module time to run its unmapped code.
    std::this_thread::sleep_for(std::chrono::milliseconds(700));
    std::printf("PASS survived unload\n");
    return 0;
}

int exit_with_release_queued(bool disable_drain) {
    if (disable_drain) gpu_runtime::detail::disable_device_release_drain_for_test();
    gpu_runtime::detail::release_device_in_background([] {
        std::this_thread::sleep_for(std::chrono::milliseconds(300));
        std::printf("released before exit\n");
        std::fflush(stdout);
    });
    return 0;  // returns while the release is still queued
}

}  // namespace

int main(int argc, char** argv) {
    if (argc >= 3 && std::strcmp(argv[1], "unload") == 0) return unload(argv[2], false);
    if (argc >= 3 && std::strcmp(argv[1], "unload-no-drain") == 0) return unload(argv[2], true);
    if (argc >= 2 && std::strcmp(argv[1], "exit") == 0) return exit_with_release_queued(false);
    if (argc >= 2 && std::strcmp(argv[1], "exit-no-drain") == 0) return exit_with_release_queued(true);
    std::fprintf(stderr, "usage: %s unload|unload-no-drain <module> | exit\n", argv[0]);
    return 2;
}
