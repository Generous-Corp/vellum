// The Windows Bonjour backend loads `dnssd.dll` at run time and only from the
// system directory, so a machine without Bonjour reports no discovery backend
// instead of failing to start or failing to load, and a dnssd.dll planted
// beside the executable or in the working directory is never loaded. A hosted
// Windows runner has no Bonjour, which is the case the first test proves; on a
// machine that has it that case is skipped. Both ask the backend's own loader
// (open_trusted_dnssd) whether Bonjour is there, so neither runs a search by
// name itself.

#include "framework_test.hpp"

#include "bonjour_dnssd.hpp"

#include <vellum/events/service_discovery.hpp>

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include <memory>
#include <string>
#include <vector>

namespace {

using vellum::events::detail::dnssd::open_trusted_dnssd;
using vellum::events::detail::dnssd::TrustedLoadRecord;

FRAMEWORK_TEST(no_backend_installs_without_dnssd_dll) {
    if (open_trusted_dnssd() != nullptr) {
        framework_test::skip_case("this machine has Bonjour installed");
        return;
    }
    vellum::events::NetworkServiceDiscovery nsd;
    CHECK(!vellum::events::install_default_backend(nsd));
}

std::wstring module_path(HMODULE module) {
    std::wstring path(32768, L'\0');
    const DWORD n = GetModuleFileNameW(module, path.data(), static_cast<DWORD>(path.size()));
    path.resize(n < path.size() ? n : 0);
    return path;
}

std::wstring directory_of(const std::wstring& path) {
    const auto slash = path.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring{} : path.substr(0, slash);
}

bool same_path(const std::wstring& a, const std::wstring& b) {
    return CompareStringOrdinal(a.c_str(), static_cast<int>(a.size()), b.c_str(), static_cast<int>(b.size()), TRUE)
           == CSTR_EQUAL;
}

std::wstring system_directory() {
    wchar_t dir[MAX_PATH];
    const UINT n = GetSystemDirectoryW(dir, MAX_PATH);
    return n == 0 || n >= MAX_PATH ? std::wstring{} : std::wstring(dir, n);
}

// A loadable DLL named dnssd.dll in each untrusted place the default search
// order visits first: the executable's directory and the working directory.
// It is a copy of a harmless system DLL. The test owns only what it creates:
// a fresh directory (CreateDirectoryW must succeed, so it is never reused) and
// copies made with bFailIfExists, so an existing dnssd.dll is never overwritten
// and is never deleted. If one already sits beside the executable, the case
// is skipped rather than touched.
struct PlantedDnssd {
    std::wstring old_cwd;
    std::wstring temp_dir;
    std::vector<std::wstring> paths;

    bool plant() {
        const std::wstring source = system_directory() + L"\\version.dll";
        const std::wstring exe_dir = directory_of(module_path(nullptr));
        wchar_t temp[MAX_PATH + 1];
        const DWORD tn = GetTempPathW(MAX_PATH + 1, temp);
        if (exe_dir.empty() || tn == 0 || tn > MAX_PATH)
            return false;
        for (int attempt = 0; attempt < 16 && temp_dir.empty(); ++attempt) {
            const std::wstring candidate = std::wstring(temp, tn) + L"vellum-planted-dnssd-"
                                           + std::to_wstring(GetCurrentProcessId()) + L"-"
                                           + std::to_wstring(GetTickCount64()) + L"-" + std::to_wstring(attempt);
            if (CreateDirectoryW(candidate.c_str(), nullptr))
                temp_dir = candidate;
        }
        if (temp_dir.empty())
            return false;
        for (const std::wstring& dir : {exe_dir, temp_dir}) {
            const std::wstring path = dir + L"\\dnssd.dll";
            if (!CopyFileW(source.c_str(), path.c_str(), TRUE))
                return false;
            paths.push_back(path);
        }
        std::wstring cwd(32768, L'\0');
        cwd.resize(GetCurrentDirectoryW(static_cast<DWORD>(cwd.size()), cwd.data()));
        old_cwd = cwd;
        return !old_cwd.empty() && SetCurrentDirectoryW(temp_dir.c_str());
    }

    // Removes only the files this object copied and the directory it created.
    ~PlantedDnssd() {
        if (!old_cwd.empty())
            SetCurrentDirectoryW(old_cwd.c_str());
        for (const std::wstring& path : paths)
            DeleteFileW(path.c_str());
        if (!temp_dir.empty())
            RemoveDirectoryW(temp_dir.c_str());
    }
};

bool any_planted_copy_loaded(const PlantedDnssd& planted) {
    for (const std::wstring& path : planted.paths)
        if (GetModuleHandleW(path.c_str()) != nullptr)
            return true;
    return false;
}

FRAMEWORK_TEST(a_dnssd_dll_planted_beside_the_exe_or_in_the_cwd_is_never_loaded) {
    PlantedDnssd planted;
    if (!planted.plant()) {
        framework_test::skip_case("cannot create a dnssd.dll fixture without overwriting an existing file");
        return;
    }

    // The test never loads by bare name itself. It asserts what the production
    // loader asked the OS for, which holds even if the load is rejected and
    // unloaded before any module check could run: the absolute system
    // directory path, and flags that restrict the search to System32.
    TrustedLoadRecord record;
    std::shared_ptr<void> trusted = open_trusted_dnssd(&record);
    CHECK(same_path(record.path, system_directory() + L"\\dnssd.dll"));
    CHECK((record.flags & LOAD_LIBRARY_SEARCH_SYSTEM32) != 0);
    CHECK((record.flags & LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR) != 0);
    for (const std::wstring& planted_path : planted.paths)
        CHECK(!same_path(record.path, planted_path));
    CHECK(!any_planted_copy_loaded(planted));
    if (trusted)
        CHECK(same_path(directory_of(module_path(static_cast<HMODULE>(trusted.get()))), system_directory()));

    // So does the production entry point, whether or not Bonjour is installed.
    vellum::events::NetworkServiceDiscovery nsd;
    const bool installed = vellum::events::install_default_backend(nsd);
    CHECK(installed == (trusted != nullptr));
    CHECK(!any_planted_copy_loaded(planted));
}

} // namespace

int main() { return framework_test::run_all(); }
