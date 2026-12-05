// A loadable module that links gpu-runtime statically, as a plug-in does. It
// hands one slow release to its device-release queue; the code that release
// runs lives in this module.

#include "detail/device_release.hpp"

#include <chrono>
#include <cstdio>
#include <thread>

extern "C" __attribute__((visibility("default"))) void device_release_module_hand_over(
    int sleep_ms, int disable_drain) {
    if (disable_drain) gpu_runtime::detail::disable_device_release_drain_for_test();
    gpu_runtime::detail::release_device_in_background([sleep_ms] {
        std::this_thread::sleep_for(std::chrono::milliseconds(sleep_ms));
        std::fprintf(stderr, "module release finished\n");
    });
}
