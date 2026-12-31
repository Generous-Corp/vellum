#pragma once

#include "component_registry.hpp"
#include "options.hpp"

#include <vellum/authoring/js_application.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>

#include <cstdint>
#include <memory>
#include <string>
#include <string_view>
#include <vector>

/// Running an application without a window, on every platform: the steps of a
/// scenario, its captures and its state file.
namespace vellum::app_host {

/// Loads every module, or stops at the first that fails.
[[nodiscard]] bool load_components(const std::vector<ComponentModuleSpec>& specs,
                                   ComponentRegistry& registry, std::string* error);

/// Whether `surface` draws with Graphite on this platform's own GPU interface,
/// into a window when `native`.
[[nodiscard]] bool validate_gpu(const graphics::SkiaDawnSurface& surface, bool native,
                                std::string* error);

/// The rendered application on a surface without a window, or null.
[[nodiscard]] std::unique_ptr<graphics::SkiaDawnSurface> render_offscreen(
    const authoring::RenderedApplication& rendered, std::uint32_t scale, std::string* error);

/// Whether `options` ask for anything that runs without a window.
[[nodiscard]] bool runs_headless(const Options& options);

/// Runs `options` on `bundle` and returns the exit status of the process.
[[nodiscard]] int run_headless(const Options& options, std::string_view bundle,
                               const authoring::JsApplicationOptions& application_options);

}  // namespace vellum::app_host
