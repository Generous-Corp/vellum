#pragma once

// Keeps the image holding `address` loaded until the process exits. A block
// queued for later (the release that follows a file drag) cannot be withdrawn,
// so the code it runs must still be there. macOS already never unloads an image
// with Objective-C classes; this does not rely on it.

#include <dlfcn.h>

namespace vellum::platform::detail {

inline bool keep_binary_loaded(const void* address) noexcept {
    Dl_info info{};
    if (dladdr(address, &info) == 0 || info.dli_fname == nullptr)
        return false;
    // Never closed: the reference is the point.
    return dlopen(info.dli_fname, RTLD_LAZY | RTLD_NOLOAD | RTLD_NODELETE) != nullptr;
}

}  // namespace vellum::platform::detail
