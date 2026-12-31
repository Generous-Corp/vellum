// The application beside a host: what its description must say, and where its
// components and its state are.
#include "packaged_application.hpp"

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <random>
#include <string>
#include <string_view>

namespace {

namespace fs = std::filesystem;
using vellum::app_host::read_packaged_application;

bool ok = true;

void expect(bool condition, std::string_view message, std::string_view detail = {}) {
    if (condition) return;
    std::cerr << "FAILED: " << message << (detail.empty() ? "" : ": ") << detail << '\n';
    ok = false;
}

void write(const fs::path& path, std::string_view text) {
    fs::create_directories(path.parent_path());
    std::ofstream(path, std::ios::binary) << text;
}

#if defined(_WIN32)
constexpr const char* kLibrary = ".dll";
#elif defined(__APPLE__)
constexpr const char* kLibrary = ".dylib";
#else
constexpr const char* kLibrary = ".so";
#endif

void set_variable(const char* name, const std::string& value) {
#if defined(_WIN32)
    _putenv_s(name, value.c_str());
#else
    setenv(name, value.c_str(), 1);
#endif
}

}  // namespace

int main() {
    // A name outside ASCII, which Windows' narrow paths cannot hold.
    const auto root = fs::temp_directory_path() /
        (std::u8string(u8"vellum-\u00e4\u65e5-") +
         fs::path(std::to_string(std::random_device{}())).u8string());
    const auto description = root / "resources" / "app.json";
    const auto state = root / "state";
    std::string error;
    const auto read = [&](std::string_view text) {
        write(description, text);
        error.clear();
        return read_packaged_application(root, state, error);
    };

    fs::create_directories(root);
    expect(!read_packaged_application(root, state, error) && error.empty(),
           "a host alone has no application", error);
    expect(!read_packaged_application({}, state, error) && error.empty(),
           "nor has one whose directory is unknown", error);

    constexpr std::string_view kComplete =
        R"({"schema":"vellum.packaged-app.v1","name":"Näme","identifier":"dev.example.app-1",)"
        R"("version":"1.2.3","persistence":"state-v1"})";
    auto application = read(kComplete);
    expect(application && application->name == "Näme" && application->version == "1.2.3" &&
               application->identifier == "dev.example.app-1" &&
               application->bundle == root / "resources" / "app.js" &&
               application->state_file == state / "dev.example.app-1" / "vellum-state-v1.json" &&
               application->components.empty(), "a description is read", error);
    write(root / "components" / (std::string("second") + kLibrary), "x");
    write(root / "components" / (std::string("first") + kLibrary), "x");
    write(root / "components" / "readme.txt", "x");
    fs::create_directories(root / "components" / (std::string("folder") + kLibrary));
    application = read(kComplete);
    expect(application && application->components.size() == 2U &&
               application->components[0].component_id == "first" &&
               application->components[0].path == root / "components" / (std::string("first") + kLibrary) &&
               application->components[1].component_id == "second",
           "its components are the libraries, in order", error);
    expect(!read_packaged_application(root, {}, error) && !error.empty(),
           "state without a directory for it is refused");
    application = read(R"({"schema":"vellum.packaged-app.v1","name":"n","identifier":"a.b","version":"1",)"
                       R"("persistence":"denied"})");
    expect(application && application->state_file.empty(), "without state there is no file", error);

    for (const std::string_view broken : {
             std::string_view(""), std::string_view("{"), std::string_view("{}"),
             std::string_view(R"({"schema":"vellum.packaged-app.v2","name":"n","identifier":"a.b","version":"1"})"),
             std::string_view(R"({"schema":"vellum.packaged-app.v1","identifier":"a.b","version":"1"})"),
             std::string_view(R"({"schema":"vellum.packaged-app.v1","name":"n","identifier":"a.b"})")}) {
        expect(!read(broken) && !error.empty(), "an incomplete description is refused", broken);
    }
    for (const std::string identifier : {"", "app", ".a", "a.", "a..b", "../a.b", "a/b.c", "a\\\\b.c", "a b.c"}) {
        expect(!read(R"({"schema":"vellum.packaged-app.v1","name":"n","version":"1","identifier":")" +
                     identifier + "\"}") && !error.empty(), "an unsafe identifier is refused", identifier);
    }
    fs::remove_all(root);

    expect(fs::exists(vellum::app_host::program_directory()), "the program knows its directory");
#if defined(_WIN32)
    set_variable("LOCALAPPDATA", "C:\\state");
    expect(vellum::app_host::user_state_directory() == fs::path("C:\\state"), "the user's directory");
    set_variable("LOCALAPPDATA", "");
#else
    set_variable("HOME", "/home/user");
    set_variable("XDG_STATE_HOME", "/state");
    expect(vellum::app_host::user_state_directory() == fs::path("/state"), "the user's directory");
    set_variable("XDG_STATE_HOME", "relative");
    expect(vellum::app_host::user_state_directory() == fs::path("/home/user/.local/state"),
           "a relative one is ignored");
    set_variable("XDG_STATE_HOME", "");
    set_variable("HOME", "");
#endif
    expect(vellum::app_host::user_state_directory().empty(), "and without one there is none");
    if (ok) std::cout << "packaged application: ok\n";
    return ok ? 0 : 1;
}
