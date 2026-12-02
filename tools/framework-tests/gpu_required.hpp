// What a GPU probe does when no GPU is available. Normally the executable
// skips (exit 77). In the GPU lane (VELLUM_REQUIRE_GPU=ON the target is built
// with VELLUM_REQUIRE_GPU_DEVICE) the same condition is a failure, so an
// initialization regression cannot turn the coverage into a skip.
#pragma once

#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace framework_test {

#ifdef VELLUM_REQUIRE_GPU_DEVICE
constexpr int kNoGpuExit = 1;
#else
constexpr int kNoGpuExit = 77;
#endif

// Set by the required-GPU negative control to make the probe behave as if no
// device could be created, on any host.
inline bool gpu_forced_unavailable() {
    const char* forced = std::getenv("VELLUM_TEST_FORCE_GPU_UNAVAILABLE");
    return forced != nullptr && std::strcmp(forced, "1") == 0;
}

// Reports why the probe cannot run and returns the exit code to use.
inline int gpu_unavailable(const char* reason, const char* detail = "") {
    std::printf("%s %s%s%s\n", kNoGpuExit == 1 ? "FAIL" : "SKIP", reason,
                detail[0] != '\0' ? ": " : "", detail);
    return kNoGpuExit;
}

} // namespace framework_test
