#pragma once

#include <vellum/platform/win32_sane.hpp>
#include <functional>

struct IRawElementProviderSimple;

namespace vellum::view {

class AccessibilityRegistration;
class View;

extern "C" LRESULT vellum_uia_handle_wm_getobject(void* handle, HWND hwnd,
                                                  WPARAM wparam, LPARAM lparam);

// Root View coordinates to client pixels, before adding the HWND origin.
struct UiaClientTransform {
    double sx = 1.0;
    double sy = 1.0;
    double tx = 0.0;
    double ty = 0.0;

    constexpr double screen_x(double x, double origin) const {
        return origin + tx + x * sx;
    }
    constexpr double screen_y(double y, double origin) const {
        return origin + ty + y * sy;
    }
};

using UiaTransformSource = std::function<UiaClientTransform()>;
UiaClientTransform uia_dpi_transform(HWND hwnd);
void* init_uia_accessibility(View& root, HWND hwnd, UiaTransformSource transform);
void install_uia_window_subclass(View& root, HWND hwnd,
                                 AccessibilityRegistration& registration,
                                 UiaTransformSource transform = {});

using UiaDisconnectObserver = void (*)(IRawElementProviderSimple*);
void set_uia_disconnect_observer_for_testing(UiaDisconnectObserver observer);

enum class UiaAccessibilityEvent {
    value_changed,
    focus_changed,
    name_changed,
};

/// Raise one UIA notification through the session that owns `handle`.
/// Provider lookup and all COM lifetime leases remain private to the main UIA
/// implementation; callers do not depend on concrete provider types.
void raise_uia_accessibility_event(void* handle, View& target,
                                   UiaAccessibilityEvent event);

} // namespace vellum::view
