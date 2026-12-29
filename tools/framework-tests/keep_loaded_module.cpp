// Stands in for a plug-in that queued work and is then unloaded.
#include "../../framework/core/platform/src/keep_loaded.hpp"

namespace {
int anchor = 0;
}

extern "C" __attribute__((visibility("default"))) bool keep_this_module_loaded() {
    return vellum::platform::detail::keep_binary_loaded(&anchor);
}
