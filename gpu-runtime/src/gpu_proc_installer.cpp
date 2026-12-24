#include <gpu_runtime/gpu_proc_installer.hpp>

#include <gpu_runtime/dawn_bootstrap.hpp>
#include <gpu_runtime/dawn_native_bootstrap.hpp>

#include "gpu_proc_installer_registry.hpp"

#include "detail/editor_dawn_procs.hpp"
#include "detail/log.hpp"

#include <mutex>
#include <string>

namespace gpu_runtime {

namespace detail {

// The default installer defers to the bootstrap coordinator, the image's only
// proc-table installer. A table another component already bootstrapped is
// used as it is. Otherwise the native bootstrap installs Dawn's native procs,
// unless this build leaves the table to the host, in which case every Dawn
// object creation fails until the host registers a bootstrap or an installer.
bool install_default_dawn_procs(void* /*context*/, std::string* error) {
    if (dawn_bootstrap_is_registered())
        return true;
#if defined(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
    if (error != nullptr)
        *error = "the host owns Dawn's proc table and has not bootstrapped it; register a "
                 "Dawn bootstrap or call set_dawn_proc_installer() before creating any "
                 "GpuSurface or GpuCompute";
    return false;
#else
    return register_native_dawn_bootstrap({}, error);
#endif
}

} // namespace detail

namespace {

detail::DawnProcInstallerRegistry& registry() {
    static detail::DawnProcInstallerRegistry instance(
        DawnProcInstaller{&detail::install_default_dawn_procs, nullptr});
    return instance;
}

} // namespace

bool set_dawn_proc_installer(const DawnProcInstaller& installer, std::string* error) {
    std::string reason;
    if (registry().set(installer, &reason))
        return true;
    detail::log_error("set_dawn_proc_installer: {}", reason);
    if (error != nullptr)
        *error = std::move(reason);
    return false;
}

bool ensure_dawn_procs(std::string* error) {
    return registry().ensure(error);
}

bool dawn_proc_installer_is_registered() {
    return registry().has_host_installer();
}

bool ensure_editor_dawn_procs(std::string* error) {
#if defined(GPU_RUNTIME_HOST_OWNS_DAWN_PROCS)
    // One editor decides at a time: the coordinator refuses a registration made
    // while another is running.
    static std::mutex mutex;
    std::lock_guard lock(mutex);
    std::string reason;
    if (ensure_dawn_procs(&reason))
        return true;
    std::string refusal;
    if (dawn_bootstrap_was_refused(&refusal))
        reason = "a Dawn bootstrap was refused: " + refusal;
    else if (!registry().has_host_installer() &&
             register_native_dawn_bootstrap({}, &reason) && ensure_dawn_procs(&reason))
        return true;
    if (error != nullptr)
        *error = std::move(reason);
    return false;
#else
    return ensure_dawn_procs(error);
#endif
}

} // namespace gpu_runtime
