#pragma once

#include <vellum/platform/win32_sane.hpp>

struct IRawElementProviderSimple;

namespace vellum::view {

class AccessibilityRegistration;
class View;

extern "C" LRESULT vellum_uia_handle_wm_getobject(void* handle, HWND hwnd,
                                                  WPARAM wparam, LPARAM lparam);

void install_uia_window_subclass(View& root, HWND hwnd,
                                 AccessibilityRegistration& registration);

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
