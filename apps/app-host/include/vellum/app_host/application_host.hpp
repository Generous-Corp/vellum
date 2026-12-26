// SPDX-License-Identifier: MIT
#pragma once

#ifdef __OBJC__
#import <Cocoa/Cocoa.h>

#include <cstdint>
#include <filesystem>
#include <functional>
#include <string>
#include <string_view>
#include <vector>

namespace vellum::app_host {

/// Receives the mounted model's serialized state on the UI thread. The view
/// owns the callback. The caller releases the view before destroying state
/// referenced by the callback. The observer must not reenter the view.
/// Observes the current application model after a successful mutation.
using StateObserver = std::function<void(std::string_view)>;

/// Creates an independent view for an existing Cocoa window or editor host.
/// The bundle and its optional images sidecar are read during construction.
/// An optional authoring snapshot seeds application state before observation.
/// The caller owns sizing, attachment, and first responder assignment.
/// An activating primary press can start a gesture in a non-key host window.
NSView* create_application_view(NSRect frame, const std::filesystem::path& bundle,
                                std::string_view initial_state,
                                StateObserver observer, std::string& error);

/// Replaces the application inside an embedded view on the main thread.
/// Use this outside observer callbacks to preserve the native view, window,
/// first responder and last displayed frame. A failed load leaves the current
/// application and input routes intact. The new observer receives its initial
/// snapshot during preparation. The old observer may then receive key releases
/// and a gesture cancellation before control passes to the replacement.
bool reload_application_view(NSView* view, const std::filesystem::path& bundle,
                             std::string_view initial_state,
                             StateObserver observer, std::string& error);

/// Captures the current view state with the same Skia renderer, offscreen.
bool capture_application_view(NSView* view, std::vector<std::uint8_t>& png,
                              std::string& error);

/// Dispatches a named application action with a JSON payload on the UI thread.
/// Call outside the view's state observer.
bool dispatch_application_action(NSView* view, std::string_view action,
                                 std::string_view payload_json, std::string& error);

enum class PointerPhase { down, move, up, cancel };

/// Uses the view's normal native hit testing and pointer capture on the UI
/// thread. Call outside the view's state observer.
bool dispatch_application_pointer(NSView* view, PointerPhase phase, float x, float y,
                                  std::string& error);

}  // namespace vellum::app_host
#endif

namespace vellum::app_host {
int run_host(int argc, const char* argv[]);
}
