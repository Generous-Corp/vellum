#include <vellum/render/gpu_compute.hpp>

#include <cstdint>
#include <unordered_map>
#include <unordered_set>
#include <vector>

using vellum::render::GpuCompute;
using vellum::render::GpuSurface;

class MockGpuComputeBase : public GpuCompute {
public:
    bool initialize_from_surface(GpuSurface&) override { return false; }
    bool initialize_standalone() override { return false; }
    bool initialize_from_device(void*) override { return false; }
    bool device_lost() const override { return lost; }
    void notify_device_lost() override { lost = true; }
    bool compute_magnitude(const float*, float*, uint32_t) override { return false; }
    bool complex_multiply(const float*, const float*, float*, uint32_t) override { return false; }
    bool batch_magnitude(const float*, float*, uint32_t, uint32_t) override { return false; }
    bool fft_forward(const float*, float*, uint32_t) override { return false; }
    bool fft_inverse(const float*, float*, uint32_t) override { return false; }
    bool fft_forward_timed(const float*, float*, uint32_t, double*) override { return false; }
    bool prepare_convolution(uint32_t, const float*) override { return false; }
    bool convolve(const float*, float*, uint32_t) override { return false; }
    bool prepare_convolution_batch(uint32_t, const float*, uint32_t) override { return false; }
    bool convolve_batch(const float*, float*, uint32_t, uint32_t) override { return false; }
    bool prepare_multi_convolution(uint32_t, const float*, uint32_t) override { return false; }
    bool multi_convolve(const float*, const float*, const float*, float*, uint32_t, uint32_t) override { return false; }
    bool multi_convolve_timed(const float*, const float*, const float*, float*, uint32_t, uint32_t, double*) override { return false; }
    bool prepare_multi_fdl(uint32_t, const float*, uint32_t, uint32_t) override { return false; }
    bool multi_fdl_convolve(const float*, const float*, const float*, float*, uint32_t, uint32_t) override { return false; }
    bool prepare_spectral_stack(uint32_t, uint32_t, uint32_t) override { return false; }
    bool spectral_stack_set_layer(uint32_t, const float*, const float*, uint32_t, uint32_t) override { return false; }
    bool spectral_stack_render(const float*, uint32_t, float, float, uint32_t, float*, uint32_t) override { return false; }
    bool matmul(const float*, const float*, float*, uint32_t, uint32_t, uint32_t) override { return false; }
    bool additive_synth(const float*, float*, uint32_t, uint32_t, float, float) override { return false; }
    bool modal_strike(const float*, float*, uint32_t, uint32_t, float, float) override { return false; }
    bool granular_cloud(const float*, const float*, float*, uint32_t, uint32_t, uint32_t) override { return false; }
    bool dense_tanh(const float*, const float*, const float*, float*, uint32_t, uint32_t) override { return false; }
    bool prepare_conv_stack(uint32_t, uint32_t, const uint32_t*, uint32_t, const float*, uint32_t, uint32_t, float) override { return false; }
    bool conv_stack_forward(const float*, float*, uint32_t) override { return false; }
    bool prepare_wavenet(const WavenetLayerArraySpec*, uint32_t, const float*, uint32_t, uint32_t, float, uint32_t) override { return false; }
    bool wavenet_forward(const float*, float*, uint32_t, uint32_t instance) override {
        ++forward_calls[instance];
        return !fail.contains(instance);
    }
    uint64_t compute_magnitude_async(const float*, float*, uint32_t, std::chrono::microseconds, ReadbackCallback) override { return 0; }
    uint64_t convolve_batch_async(const float*, float*, uint32_t, uint32_t, std::chrono::microseconds, ReadbackCallback) override { return 0; }
    std::size_t poll_readbacks() override { return 0; }
    std::size_t readbacks_in_flight() const override { return 0; }
    void set_max_readbacks_in_flight(std::size_t) override {}
    AsyncStats async_stats() const override { return {}; }
    const char* kernel_source(const char*) const override { return nullptr; }
    bool override_kernel_source(const char*, const char*) override { return false; }
    CapabilityReport capabilities() const override { return {}; }
    DeviceSharingReport verify_device_sharing(GpuSurface&) override { return {}; }
    std::vector<BenchmarkResult> benchmark_magnitude(const std::vector<uint32_t>&, int) override { return {}; }
    std::vector<BenchmarkResult> benchmark_complex_multiply(const std::vector<uint32_t>&, int) override { return {}; }
#ifdef VELLUM_BENCHMARK
#if VELLUM_GPU_RUNTIME
    void set_bench_counters(vellum::render::bench::PerfCounters*) override {}
#else
    void set_bench_counters(vellum::render::bench::PerfCounters*) override {}
#endif
#endif

    std::unordered_map<uint32_t, int> forward_calls;
    std::unordered_set<uint32_t> fail;
    bool lost = false;
};

class MockGpuCompute final : public MockGpuComputeBase {
public:
#if !VELLUM_GPU_RUNTIME
    bool wavenet_prepared(uint32_t, uint32_t instance) const override {
        return prepared.contains(instance);
    }
#endif
    std::unordered_set<uint32_t> prepared;
};

class BaseDefaultMock final : public MockGpuComputeBase {
};

int main() {
    float in0[1] = {0.0f};
    float in1[1] = {0.0f};
    float out0[1] = {0.0f};
    float out1[1] = {0.0f};
    const float* inputs[] = {in0, in1};
    float* outputs[] = {out0, out1};
    uint32_t instances[] = {0, 1};

    MockGpuCompute compute;
    compute.prepared.insert(0);
    if (compute.wavenet_forward_batch(inputs, outputs, instances, 2, 1) || !compute.forward_calls.empty())
        return 1;

    outputs[1] = nullptr;
    if (compute.wavenet_forward_batch(inputs, outputs, instances, 2, 1) || !compute.forward_calls.empty())
        return 1;

    outputs[1] = out1;
    compute.prepared.insert(1);
    if (!compute.wavenet_forward_batch(inputs, outputs, instances, 2, 1)
        || compute.forward_calls[0] != 1 || compute.forward_calls[1] != 1)
        return 1;

    // An execution failure after an earlier instance ran cannot be rolled back,
    // so the fallback reports the device lost; a failure on the first forward
    // advanced nothing and leaves the device usable.
    MockGpuCompute partial;
    partial.prepared = {0, 1};
    partial.fail.insert(1);
    if (partial.wavenet_forward_batch(inputs, outputs, instances, 2, 1) || !partial.device_lost()
        || partial.forward_calls[0] != 1 || partial.forward_calls[1] != 1)
        return 1;

    MockGpuCompute first;
    first.prepared = {0, 1};
    first.fail.insert(0);
    if (first.wavenet_forward_batch(inputs, outputs, instances, 2, 1) || first.device_lost()
        || first.forward_calls[0] != 1 || first.forward_calls.count(1) != 0)
        return 1;

    BaseDefaultMock base_default;
    if (base_default.wavenet_forward_batch(inputs, outputs, instances, 2, 1)
        || !base_default.forward_calls.empty())
        return 1;
    return 0;
}
