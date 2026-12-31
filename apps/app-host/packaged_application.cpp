#include "packaged_application.hpp"

#include "application_files.hpp"
#include "application_json.hpp"

#include <algorithm>
#include <cstdlib>
#include <string_view>
#include <system_error>

#if defined(_WIN32)
#include <windows.h>
#elif defined(__APPLE__)
#include <mach-o/dyld.h>
#endif

namespace vellum::app_host {

namespace {

namespace fs = std::filesystem;
namespace json = authoring::application_json;

#if defined(_WIN32)
constexpr const char* kLibrary = ".dll";
#elif defined(__APPLE__)
constexpr const char* kLibrary = ".dylib";
#else
constexpr const char* kLibrary = ".so";
#endif

/// Whether `identifier` is a reverse-DNS name, which is also a safe name for a
/// directory.
bool valid_identifier(std::string_view identifier) {
    bool dotted = false;
    char last = '.';
    for (const char c : identifier) {
        const bool letter = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                            (c >= '0' && c <= '9') || c == '-';
        if (!letter && (c != '.' || last == '.')) return false;
        dotted |= c == '.';
        last = c;
    }
    return dotted && last != '.' && identifier.size() <= 200U;
}

bool read_components(const fs::path& directory, std::vector<ComponentModuleSpec>& components) {
    std::error_code failure;
    if (!fs::exists(directory, failure)) return !failure;
    for (fs::directory_iterator entry(directory, failure), end; !failure && entry != end;
         entry.increment(failure)) {
        const auto& path = entry->path();
        if (path.extension() != kLibrary || !entry->is_regular_file(failure)) continue;
        const auto id = path.stem().u8string();
        components.push_back({.component_id = std::string(id.begin(), id.end()), .path = path});
    }
    std::ranges::sort(components, {}, &ComponentModuleSpec::component_id);
    return !failure;
}

}  // namespace

std::optional<PackagedApplication> read_packaged_application(
    const fs::path& directory, const fs::path& state_directory, std::string& error) {
    const auto description = directory / "resources" / "app.json";
    std::error_code failure;
    if (directory.empty() || !fs::exists(description, failure)) return std::nullopt;
    const auto refuse = [&](const char* reason) {
        error = std::string("resources/app.json ") + reason;
        return std::nullopt;
    };
    std::string text;
    json::Value document;
    if (!read_file(description, text)) return refuse("could not be read");
    if (!json::parse(text, document, &error)) return refuse("is not JSON");
    if (!json::equals(document["schema"], "vellum.packaged-app.v1"))
        return refuse("has an unknown schema");
    PackagedApplication application{.bundle = directory / "resources" / "app.js",
                                    .components = {},
                                    .name = document["name"].string(),
                                    .identifier = document["identifier"].string(),
                                    .version = document["version"].string(),
                                    .state_file = {}};
    if (application.name.empty() || application.version.empty() ||
        !valid_identifier(application.identifier))
        return refuse("needs a name, a version and a reverse-DNS identifier");
    if (json::equals(document["persistence"], "state-v1")) {
        if (state_directory.empty()) {
            error = "there is no directory for the application's state";
            return std::nullopt;
        }
        application.state_file =
            state_directory / fs::path(application.identifier) / "vellum-state-v1.json";
    }
    if (!read_components(directory / "components", application.components)) {
        error = "the application's components could not be listed";
        return std::nullopt;
    }
    return application;
}

fs::path program_directory() {
#if defined(_WIN32)
    std::wstring path(260U, L'\0');
    for (;;) {
        const DWORD length =
            GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size()));
        if (length == 0) return {};
        if (length < path.size()) return fs::path(path.substr(0, length)).parent_path();
        path.resize(path.size() * 2U);
    }
#elif defined(__APPLE__)
    std::string path(4096U, '\0');
    std::uint32_t size = static_cast<std::uint32_t>(path.size());
    if (_NSGetExecutablePath(path.data(), &size) != 0) return {};
    std::error_code failure;
    const auto resolved = fs::canonical(path.c_str(), failure);
    return failure ? fs::path() : resolved.parent_path();
#else
    std::error_code failure;
    const auto path = fs::read_symlink("/proc/self/exe", failure);
    return failure ? fs::path() : path.parent_path();
#endif
}

fs::path user_state_directory() {
#if defined(_WIN32)
    const wchar_t* local = _wgetenv(L"LOCALAPPDATA");
    const fs::path directory = local == nullptr ? fs::path() : fs::path(local);
#else
    const char* state = std::getenv("XDG_STATE_HOME");
    const char* home = std::getenv("HOME");
    // The specification ignores a relative directory.
    fs::path directory = state == nullptr ? fs::path() : fs::path(state);
    if (!directory.is_absolute() && home != nullptr)
        directory = fs::path(home) / ".local" / "state";
#endif
    return directory.is_absolute() ? directory : fs::path();
}

}  // namespace vellum::app_host
