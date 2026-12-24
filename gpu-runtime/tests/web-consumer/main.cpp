// Convolves blocks with a unit impulse on the page's WebGPU device, with GPU
// timing on. The output of every block must equal its input.

#include <gpu_runtime/gpu_compute.hpp>

#include <emscripten/emscripten.h>
#include <webgpu/webgpu.h>

#include <chrono>
#include <cmath>
#include <cstdint>
#include <memory>
#include <vector>

namespace {

constexpr std::uint32_t kSize = 256;
constexpr int kBlocks = 8;

enum Verdict { Running, Passed, NoDevice, Refused, NotDelivered, AllZero, Wrong };

std::unique_ptr<gpu_runtime::GpuCompute> gpu;
std::vector<float> input, output;
int block = 0;
Verdict state = Running;

void submit();

void judge(const gpu_runtime::GpuCompute::ReadbackResult& result) {
    if (result.status != gpu_runtime::GpuCompute::ReadbackStatus::Success) {
        state = NotDelivered;
        return;
    }
    bool zero = true, equal = true;
    for (std::size_t i = 0; i < input.size(); ++i) {
        zero = zero && output[i] == 0.0f;
        equal = equal && std::abs(output[i] - input[i]) < 1e-3f;
    }
    if (zero) state = AllZero;
    else if (!equal) state = Wrong;
    else if (++block == kBlocks) state = Passed;
    else submit();
}

void submit() {
    for (std::uint32_t i = 0; i < kSize; ++i) {
        input[2 * i] = std::sin(0.05f * static_cast<float>(i + 1 + block));
        input[2 * i + 1] = 0.0f;
    }
    if (gpu->convolve_batch_async(input.data(), output.data(), kSize, 1,
                                  std::chrono::seconds(10), judge) == 0)
        state = Refused;
}

}  // namespace

extern "C" {

EMSCRIPTEN_KEEPALIVE void start() {
    gpu = gpu_runtime::GpuCompute::create();
    if (!gpu || !gpu->initialize_from_device(emscripten_webgpu_get_device())) {
        state = NoDevice;
        return;
    }
    gpu->set_async_timing_enabled(true);
    // The spectrum of a unit impulse is 1 everywhere.
    std::vector<float> spectrum(2 * kSize, 0.0f);
    for (std::uint32_t i = 0; i < kSize; ++i) spectrum[2 * i] = 1.0f;
    input.assign(2 * kSize, 0.0f);
    output.assign(2 * kSize, 0.0f);
    if (!gpu->prepare_convolution_batch(kSize, spectrum.data(), 1)) state = Refused;
    else submit();
}

EMSCRIPTEN_KEEPALIVE int verdict() {
    if (state == Running) gpu->poll_readbacks();
    return state;
}
}
