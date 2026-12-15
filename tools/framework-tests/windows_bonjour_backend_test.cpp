// The Windows Bonjour backend resolves `dnssd.dll` at run time, so a machine
// without the Bonjour SDK reports no discovery backend instead of failing to
// start or failing to load. A hosted Windows runner has no Bonjour, which is the
// case this proves; on a machine that has it the case is skipped.

#include "framework_test.hpp"

#include <vellum/events/service_discovery.hpp>

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

namespace {

bool dnssd_is_loadable() {
    HMODULE module = LoadLibraryW(L"dnssd.dll");
    if (module == nullptr)
        return false;
    FreeLibrary(module);
    return true;
}

FRAMEWORK_TEST(no_backend_installs_without_dnssd_dll) {
    if (dnssd_is_loadable()) {
        framework_test::skip_case("this machine has Bonjour installed");
        return;
    }
    vellum::events::NetworkServiceDiscovery nsd;
    CHECK(!vellum::events::install_default_backend(nsd));
}

} // namespace

int main() { return framework_test::run_all(); }
