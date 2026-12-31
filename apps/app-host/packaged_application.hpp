#pragma once

#include "component_registry.hpp"

#include <filesystem>
#include <optional>
#include <string>
#include <vector>

/// The application `vellum build` puts beside its host on Linux and Windows. A
/// macOS application is a bundle and says the same in its Info.plist.
namespace vellum::app_host {

struct PackagedApplication final {
    std::filesystem::path bundle;
    std::vector<ComponentModuleSpec> components;
    /// The window's title.
    std::string name;
    std::string identifier;
    std::string version;
    /// Where the application keeps its state, or empty when it keeps none.
    std::filesystem::path state_file;
};

/// Reads the application in `directory`: resources/app.json, resources/app.js
/// and the libraries in components/. Its state goes below `state_directory`.
/// Without an app.json there is none, and `error` stays empty.
[[nodiscard]] std::optional<PackagedApplication> read_packaged_application(
    const std::filesystem::path& directory, const std::filesystem::path& state_directory,
    std::string& error);

/// The directory of this program, or empty when the system does not say.
[[nodiscard]] std::filesystem::path program_directory();

/// Where applications of this user keep their state: %LOCALAPPDATA% on Windows,
/// and $XDG_STATE_HOME or ~/.local/state elsewhere. Empty when neither is set.
[[nodiscard]] std::filesystem::path user_state_directory();

}  // namespace vellum::app_host
