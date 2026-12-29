// keep_binary_loaded() holds its image past the host's unload.
#include "framework_test.hpp"

#include <dlfcn.h>

namespace {

bool is_loaded() {
    void* handle = dlopen(KEEP_LOADED_MODULE, RTLD_LAZY | RTLD_NOLOAD);
    if (handle != nullptr) dlclose(handle);
    return handle != nullptr;
}

FRAMEWORK_TEST(a_module_is_unloaded_unless_it_asked_to_stay) {
    void* handle = dlopen(KEEP_LOADED_MODULE, RTLD_NOW | RTLD_LOCAL);
    CHECK(handle != nullptr);
    if (handle == nullptr) return;
    dlclose(handle);
    CHECK(!is_loaded()); // the control: without the pin it goes

    handle = dlopen(KEEP_LOADED_MODULE, RTLD_NOW | RTLD_LOCAL);
    CHECK(handle != nullptr);
    if (handle == nullptr) return;
    auto keep = reinterpret_cast<bool (*)()>(dlsym(handle, "keep_this_module_loaded"));
    CHECK(keep != nullptr);
    if (keep == nullptr) return;
    CHECK(keep());
    dlclose(handle);
    CHECK(is_loaded());
}

}  // namespace

int main() {
    return framework_test::run_all();
}
