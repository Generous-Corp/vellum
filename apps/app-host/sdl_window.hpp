#pragma once

#include "options.hpp"

#include <vellum/authoring/js_application.hpp>

#include <string_view>

namespace vellum::app_host {

/// Runs `bundle` in a window until the window is closed, and returns the exit
/// status of the process. Linux and Windows; macOS has a window of its own.
[[nodiscard]] int run_window(const Options& options, std::string_view bundle,
                             const authoring::JsApplicationOptions& application_options);

}  // namespace vellum::app_host
