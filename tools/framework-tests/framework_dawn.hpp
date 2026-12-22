#pragma once

#include <gpu_runtime/dawn_native_bootstrap.hpp>
#include <vellum/render/gpu_proc_installer.hpp>

namespace framework_test {

inline bool register_framework_dawn(std::string_view bundle, std::string* error) {
    if (!gpu_runtime::register_native_dawn_bootstrap(bundle, error))
        return false;

    // The framework device can have its own installer registry. Registering
    // the same Dawn revision again checks the identity without resetting procs.
    const vellum::render::DawnProcInstaller installer{
        .install = [](void*, std::string* reason) {
            return gpu_runtime::register_native_dawn_bootstrap({}, reason);
        },
    };
    return vellum::render::set_dawn_proc_installer(installer, error);
}

} // namespace framework_test
