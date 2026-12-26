// What the plug-in editor hosts and the framework's device layer use to
// bootstrap Dawn for an editor. Not part of gpu-runtime's public headers, whose
// tree is pinned by the platform records that build against it.
#pragma once

#include <string>

namespace gpu_runtime {

/// ensure_dawn_procs() for a plug-in editor, which has no host code of its own
/// to bootstrap Dawn. A host's installer, an existing bootstrap and a refused
/// bootstrap are all left to decide; only when nobody has claimed the table
/// does this register the native bootstrap, with its Dawn revision check, in
/// this image. A GpuSurface or GpuCompute created without an editor is still
/// refused. Thread-safe.
[[nodiscard]] bool ensure_editor_dawn_procs(std::string* error = nullptr);

/// Whether a bootstrap callback has refused and none has succeeded since. A
/// default that would install a table of its own must not do so then. `reason`
/// receives the last refusal.
[[nodiscard]] bool dawn_bootstrap_was_refused(std::string* reason = nullptr);

/// Whether the host registered an installer with
/// gpu_runtime::set_dawn_proc_installer(). Where the framework has a device
/// layer of its own, that installer is not the one it asks.
[[nodiscard]] bool dawn_proc_installer_is_registered();

}  // namespace gpu_runtime
