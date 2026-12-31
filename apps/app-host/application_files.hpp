#pragma once

#include <vellum/authoring/js_application.hpp>

#include <filesystem>
#include <string>

/// The files an application host reads and writes, on every platform.
namespace vellum::app_host {

/// `path` in UTF-8, for messages. On Windows path::string() and writing a path
/// to a stream throw for a name outside the code page.
[[nodiscard]] std::string path_text(const std::filesystem::path& path);

/// The whole of `path`. An empty file is a failure.
[[nodiscard]] bool read_file(const std::filesystem::path& path, std::string& output);

/// Adds the images of `<bundle>.images.json`, when there is one, to `options`:
/// an object of base64 PNG files, each named by the SHA-256 of its content.
[[nodiscard]] bool load_bundle_images(const std::filesystem::path& bundle,
                                      authoring::JsApplicationOptions& options,
                                      std::string& error);

/// Writes the application's state to `path`, at most 16 MiB. The file holds
/// either the old state or the new one, also when the host is stopped in
/// between, and keeps its permissions and access control list. An empty path
/// writes nothing.
[[nodiscard]] bool persist_state(authoring::JsApplication& application,
                                 const std::filesystem::path& path, std::string* error);

/// Restores what `persist_state` wrote and renders it. An empty path or a
/// missing file leaves the application as it started.
[[nodiscard]] bool restore_persisted_state(authoring::JsApplication& application,
                                           authoring::RenderedApplication& rendered,
                                           const std::filesystem::path& path, std::string* error);

}  // namespace vellum::app_host
