#include <gpu_runtime/dawn_native_bootstrap.hpp>

// Pulls Dawn's native implementation into the program.
bool use_dawn() {
    return gpu_runtime::register_native_dawn_bootstrap();
}
