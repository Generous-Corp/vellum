// Links only the published gpu-runtime package and the locked Dawn build.

#include <gpu_runtime/dawn_bootstrap.hpp>
#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <gpu_runtime/gpu_compute.hpp>
#include <gpu_runtime/gpu_proc_installer.hpp>
#if defined(_WIN32)
#include <gpu_runtime/gpu_surface.hpp>
#endif

#include <cstdio>
#include <cstdlib>
#include <string>

int main() {
    std::string error;
    if (gpu_runtime::runtime_version() != EXPECTED_VERSION) {
        std::fprintf(stderr, "package reports gpu-runtime %.*s\n",
                     static_cast<int>(gpu_runtime::runtime_version().size()),
                     gpu_runtime::runtime_version().data());
        return 1;
    }
    if (!gpu_runtime::register_native_dawn_bootstrap("com.example.artifact-consumer", &error) ||
        !gpu_runtime::ensure_dawn_procs(&error)) {
        std::fprintf(stderr, "Dawn bootstrap failed: %s\n", error.c_str());
        return 1;
    }
    const auto record = gpu_runtime::dawn_bootstrap_record();
    if (!record || record->bundle != "com.example.artifact-consumer" ||
        record->revision != gpu_runtime::native_dawn_revision()) {
        std::fprintf(stderr, "the bootstrap record does not name this bundle\n");
        return 1;
    }
#if defined(_WIN32)
    // The generic fallback hint can miss WARP. Select a D3D12 CPU adapter
    // on an offscreen surface and keep its device alive until compute exits.
    using Surface = gpu_runtime::GpuSurface;
    Surface::Config config{};
    config.backend_preference = Surface::AdapterBackendPreference::d3d12;
    auto surface = Surface::create_dawn();
    if (!surface || !surface->initialize(config)) {
        std::fprintf(stderr, "could not initialize the D3D12 software surface\n");
        return 1;
    }
    const auto adapter = surface->adapter_info();
    if (!adapter.available || !adapter.native_bridge || adapter.null_backend ||
        adapter.backend_type != "D3D12" || adapter.adapter_type != Surface::AdapterType::cpu) {
        std::fprintf(stderr, "expected a D3D12 software adapter, got %s %s\n",
                     adapter.backend_type.c_str(), adapter.name.c_str());
        return 1;
    }
#endif
    auto compute = gpu_runtime::GpuCompute::create();
    if (!compute) {
        std::fprintf(stderr, "GpuCompute::create() returned null\n");
        return 1;
    }
#if defined(_WIN32)
    if (!compute->initialize_from_surface(*surface)) {
        std::fprintf(stderr, "could not initialize compute on the D3D12 device\n");
        return 1;
    }
    const float pair[] = {3.0f, 4.0f};
    float magnitude = 0.0f;
    if (!compute->compute_magnitude(pair, &magnitude, 1) || magnitude != 5.0f) {
        std::fprintf(stderr, "magnitude readback failed, got %g\n", magnitude);
        return 1;
    }
    std::printf("gpu-runtime artifact consumer: ok (Dawn %s, compute up, D3D12 cpu, magnitude 5)\n",
                record->revision.c_str());
#else
    const bool up = compute->initialize_standalone();
    if (!up && std::getenv("GPU_RUNTIME_REQUIRE_ADAPTER") != nullptr) {
        std::fprintf(stderr, "no GPU adapter, and GPU_RUNTIME_REQUIRE_ADAPTER is set\n");
        return 1;
    }
    std::printf("gpu-runtime artifact consumer: ok (Dawn %s, compute %s)\n", record->revision.c_str(),
                up ? "up" : "no adapter");
#endif
    return 0;
}
