// The Windows Bonjour backend resolves `dnssd.dll` at run time, so a machine
// without the Bonjour SDK reports no discovery backend instead of failing to
// start. This proves both sides: with no `dnssd.dll` anywhere the install is
// refused, and once a library exporting the Bonjour entry points is on the
// search path the backend installs. The path of that library's directory is the
// first argument.

#include "framework_test.hpp"

#include <vellum/events/service_discovery.hpp>

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <string>

namespace {

std::wstring g_fake_directory;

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

FRAMEWORK_TEST(the_backend_installs_once_dnssd_dll_is_on_the_search_path) {
    CHECK(!g_fake_directory.empty());
    CHECK(SetDllDirectoryW(g_fake_directory.c_str()) != 0);
    CHECK(dnssd_is_loadable());
    vellum::events::NetworkServiceDiscovery nsd;
    CHECK(vellum::events::install_default_backend(nsd));
    SetDllDirectoryW(nullptr);
}

} // namespace

int wmain(int argc, wchar_t** argv) {
    if (argc > 1)
        g_fake_directory = argv[1];
    return framework_test::run_all();
}
