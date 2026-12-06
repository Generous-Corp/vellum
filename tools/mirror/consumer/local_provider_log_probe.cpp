#if __has_include(<vellum/runtime/log.hpp>)
#include <vellum/runtime/log.hpp>
namespace mirror_runtime = vellum::runtime;
#else
#include <pulp/runtime/log.hpp>
namespace mirror_runtime = pulp::runtime;
#endif

// Negative control for the installed raw-path probe. This image deliberately
// omits VELLUM_RUNTIME_LOG_SHARED_STATE, so its provider-shaped log call must
// not reach a consumer sink compiled with the shared-state definition.
extern "C" void vellum_gpu_runtime_log_delivery_probe() {
    mirror_runtime::log_info("mirror-provider-log-delivery-probe");
}
