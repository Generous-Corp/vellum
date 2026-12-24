#include <vellum/render/gpu_proc_installer.hpp>

#if !VELLUM_GPU_RUNTIME

#include "gpu_proc_installer_registry.hpp"

#include <vellum/runtime/log.hpp>

#if defined(VELLUM_DAWN_PROCS_HOST_OWNED)
#include <gpu_runtime/dawn_bootstrap.hpp>
#include <gpu_runtime/dawn_native_bootstrap.hpp>

#include <mutex>

// Declared in gpu-runtime's private detail/editor_dawn_procs.hpp.
namespace gpu_runtime {
bool dawn_bootstrap_was_refused(std::string* reason);
bool dawn_proc_installer_is_registered();
}
#endif

namespace vellum::render {

namespace detail {
#if defined(VELLUM_DAWN_PROCS_HOST_OWNED)
// The embedding host owns Dawn's proc table, so this layer installs nothing. It uses the
// table that the host's Dawn bootstrap installed, and until there is one every Dawn object
// creation fails.
bool use_host_dawn_bootstrap(void* /*context*/, std::string* error) {
    if (gpu_runtime::dawn_bootstrap_is_registered())
        return true;
    if (error != nullptr)
        *error = "Dawn proc table is host-owned (VELLUM_DAWN_PROCS_HOST_OWNED) and the host has "
                 "not installed it; register a Dawn bootstrap or call set_dawn_proc_installer() "
                 "before creating any GpuSurface or GpuCompute";
    return false;
}
#else
// Defined in gpu_proc_installer_native.cpp, the one device source that calls
// Dawn's proc-table setter.
bool install_native_dawn_procs(void* context, std::string* error);
#endif
} // namespace detail

namespace {

detail::DawnProcInstallerRegistry& registry() {
#if defined(VELLUM_DAWN_PROCS_HOST_OWNED)
    static detail::DawnProcInstallerRegistry instance(
        DawnProcInstaller{&detail::use_host_dawn_bootstrap, nullptr});
#else
    static detail::DawnProcInstallerRegistry instance(
        DawnProcInstaller{&detail::install_native_dawn_procs, nullptr});
#endif
    return instance;
}

} // namespace

bool set_dawn_proc_installer(const DawnProcInstaller& installer, std::string* error) {
    std::string reason;
    if (registry().set(installer, &reason))
        return true;
    runtime::log_error("set_dawn_proc_installer: {}", reason);
    if (error != nullptr)
        *error = std::move(reason);
    return false;
}

bool ensure_dawn_procs(std::string* error) {
    return registry().ensure(error);
}

bool ensure_editor_dawn_procs(std::string* error) {
#if defined(VELLUM_DAWN_PROCS_HOST_OWNED)
    // One editor decides at a time: the coordinator refuses a registration made
    // while another is running.
    static std::mutex mutex;
    std::lock_guard lock(mutex);
    std::string reason;
    if (ensure_dawn_procs(&reason))
        return true;
    std::string refusal;
    if (gpu_runtime::dawn_proc_installer_is_registered() && !registry().has_host_installer())
        reason = "an installer was registered with gpu_runtime::set_dawn_proc_installer(), which "
                 "this device layer does not ask; register it with "
                 "vellum::render::set_dawn_proc_installer()";
    else if (gpu_runtime::dawn_bootstrap_was_refused(&refusal))
        reason = "a Dawn bootstrap was refused: " + refusal;
    else if (!registry().has_host_installer() &&
             gpu_runtime::register_native_dawn_bootstrap({}, &reason) && ensure_dawn_procs(&reason))
        return true;
    if (error != nullptr)
        *error = std::move(reason);
    return false;
#else
    return ensure_dawn_procs(error);
#endif
}

} // namespace vellum::render

#endif // !VELLUM_GPU_RUNTIME
