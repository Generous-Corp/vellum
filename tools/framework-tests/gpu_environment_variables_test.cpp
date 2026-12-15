// The GPU device layer reads its environment variables under Vellum's
// spelling: VELLUM_GPU_LOG_BRIDGE and VELLUM_GPU_SOFTWARE_ADAPTER. The render
// unit's runtime hooks set gpu-runtime's environment prefix; gpu-runtime's own
// tests cover how a prefix composes each variable's name.

#include "framework_test.hpp"

#include <gpu_runtime/gpu_host_hooks.hpp>
#include <vellum/render/gpu_diagnostics.hpp>

#include <cstdlib>
#include <string>

FRAMEWORK_TEST(the_device_layer_reads_variables_under_the_vellum_prefix) {
    const auto options = gpu_runtime::runtime_options();
    CHECK(options.environment_prefix != nullptr);
    CHECK(std::string(options.environment_prefix ? options.environment_prefix : "") == "VELLUM_GPU_");
}

FRAMEWORK_TEST(vellum_gpu_log_bridge_turns_the_skia_log_bridge_on_and_off) {
    ::setenv("VELLUM_GPU_LOG_BRIDGE", "on", 1);
    CHECK(vellum::render::skia_log_bridge_enabled());
    ::setenv("VELLUM_GPU_LOG_BRIDGE", "off", 1);
    CHECK(!vellum::render::skia_log_bridge_enabled());
    ::unsetenv("VELLUM_GPU_LOG_BRIDGE");
}

int main() {
    return framework_test::run_all();
}
