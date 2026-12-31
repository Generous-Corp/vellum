#pragma once

// Failures that Vellum's own tests force on the window hosts. Only a build with
// VELLUM_BUILD_TESTS reads the settings; the released SDK contains neither the
// names nor the reads, and scripts/build_sdk_artifact.py checks that.

#if defined(VELLUM_HOST_TEST_FAULTS)
#include <cstdlib>
#include <string>
#if defined(_WIN32)
#include <vellum/platform/win32_sane.hpp>
#endif
#endif

namespace vellum::view::test_faults {

#if defined(VELLUM_HOST_TEST_FAULTS)
inline std::string setting(const char* name) {
#if defined(_WIN32)
    // Asked of Windows, not of this module's C runtime, which keeps a copy.
    char value[32];
    const DWORD length = GetEnvironmentVariableA(name, value, sizeof value);
    return length < sizeof value ? std::string(value, length) : std::string();
#else
    const char* value = std::getenv(name);
    return value ? value : "";
#endif
}
/// VELLUM_TEST_GPU_STARTS_FAIL=N makes each window's first N GPU starts fail.
inline bool gpu_start_fails(unsigned long earlier_starts) {
    return earlier_starts < std::strtoul(setting("VELLUM_TEST_GPU_STARTS_FAIL").c_str(), nullptr, 10);
}
/// VELLUM_TEST_PLUGIN_GPU_INIT_FAILS makes an editor's GPU initialization fail, so a test
/// can drive the CPU fallback on a machine that has a GPU: `1` before the device is created,
/// `after-surface` once Dawn has configured the window's surface.
inline bool editor_gpu_fails_before_device() {
    return setting("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS") == "1";
}
inline bool editor_gpu_fails_after_surface() {
    return setting("VELLUM_TEST_PLUGIN_GPU_INIT_FAILS") == "after-surface";
}
/// VELLUM_TEST_PLUGIN_GPU_FRAMES_FAIL=1 makes an editor's GPU frames fail.
inline bool editor_gpu_frame_fails() {
    return setting("VELLUM_TEST_PLUGIN_GPU_FRAMES_FAIL") == "1";
}
/// VELLUM_TEST_CPU_FRAME_FAILS=1 makes an editor's CPU frame miss output.
inline bool cpu_frame_fails() { return setting("VELLUM_TEST_CPU_FRAME_FAILS") == "1"; }
#else
constexpr bool gpu_start_fails(unsigned long) { return false; }
constexpr bool editor_gpu_fails_before_device() { return false; }
constexpr bool editor_gpu_fails_after_surface() { return false; }
constexpr bool editor_gpu_frame_fails() { return false; }
constexpr bool cpu_frame_fails() { return false; }
#endif

}  // namespace vellum::view::test_faults
