#pragma once

// Cross-platform entry point for the OS-native accessibility provider.
//
// Each platform ships its own `accessibility_<platform>.cpp` that
// defines `init_accessibility(View&, void* native_window)`. The header
// keeps the call site cross-platform so widgets and WindowHost can
// invoke a single function; the platform TU handles the OS nuance.
//
// The "provider" concept matches the Windows UIA / Linux AT-SPI
// architecture: the OS asks the plugin window for a provider object,
// which then walks the View tree and surfaces each View's access_role /
// access_label / access_value / access_bounds to the screen reader.
//
// macOS / iOS use NSAccessibility / UIAccessibility on the view side
// directly and do not route through init_accessibility().

#include <cstdint>
#include <memory>
#include <string>

namespace vellum::view {

class View;

/// Initialize the OS accessibility bridge for this root view. On
/// Windows this attaches a UIA fragment-root to the HWND; on Linux it
/// registers the root AtkObject with AT-SPI. Called once per window on
/// the main thread after the View tree is built.
///
/// @param root           Root of the View hierarchy exposed to a11y.
/// @param native_window  Platform window handle. HWND on Windows;
///                       pointer to the GDK/Wayland surface on Linux.
///                       Ignored on platforms that derive it another way.
/// @return  Opaque handle for later teardown via shutdown_accessibility;
///          nullptr if the platform has no provider.
void* init_accessibility(View& root, void* native_window);

/// Release any OS-side resources acquired in init_accessibility.
void shutdown_accessibility(void* handle);

/// Owns one provider handle from init_accessibility and shuts it down exactly
/// once: on `release()`, or when the owner is destroyed, whichever comes
/// first. A host can then end its provider on a normal exit and still not
/// leak it when a callback destroys the host first. The shutdown function is
/// a parameter so a test can observe it.
class AccessibilityRegistration {
public:
    using Shutdown = void (*)(void*);

    AccessibilityRegistration() = default;
    explicit AccessibilityRegistration(void* handle, Shutdown shutdown = &shutdown_accessibility)
        : handle_(handle), shutdown_(shutdown) {}
    ~AccessibilityRegistration() { release(); }

    AccessibilityRegistration(const AccessibilityRegistration&) = delete;
    AccessibilityRegistration& operator=(const AccessibilityRegistration&) = delete;
    AccessibilityRegistration(AccessibilityRegistration&& other) noexcept
        : handle_(other.handle_), shutdown_(other.shutdown_) {
        other.handle_ = nullptr;
    }
    AccessibilityRegistration& operator=(AccessibilityRegistration&& other) noexcept {
        if (this != &other) {
            release();
            handle_ = other.handle_;
            shutdown_ = other.shutdown_;
            other.handle_ = nullptr;
        }
        return *this;
    }

    /// The handle for the provider calls (pump, geometry, notifications), or
    /// nullptr when there is none or it was released.
    void* get() const noexcept { return handle_; }

    /// Shuts the provider down now; later calls, and the destructor, do
    /// nothing.
    void release() noexcept {
        void* handle = handle_;
        handle_ = nullptr;
        if (handle && shutdown_) shutdown_(handle);
    }

private:
    void* handle_ = nullptr;
    Shutdown shutdown_ = &shutdown_accessibility;
};

/// Request the provider to re-walk the View tree. Call after large
/// structural changes (tabs switched, panels added, etc.). Focus /
/// value updates don't need this — those fire per-property events.
void accessibility_tree_changed(void* handle);

/// Make every cached native node inert before a caller starts destructively
/// editing the View tree. Pair with accessibility_tree_changed() after the new
/// structure is installed. Must run on the provider root's owning UI thread.
void accessibility_tree_will_change(void* handle);
bool accessibility_tree_retirement_ready(void* handle);
void accessibility_retain_until_retired(void* handle,
                                        std::shared_ptr<void> owner) noexcept;

/// Rebuild every native provider currently attached to @p root. This is the
/// retirement barrier for a scripted tree: Windows disconnects and drains UIA
/// fragments that borrow Views before the old realm is destroyed; Linux
/// unregisters its cached AT-SPI nodes. Call on the root's owning UI thread.
void accessibility_tree_changed(View& root);
void accessibility_tree_will_change(View& root);
bool accessibility_tree_retirement_ready(View& root);
void accessibility_retain_until_retired(View& root,
                                        std::shared_ptr<void> owner) noexcept;

namespace detail {
/// Provider-backend lifecycle plumbing. Platform implementations register the
/// opaque handle after initialization and unregister it before teardown so the
/// root overload above can find all providers without coupling WidgetBridge to
/// a particular host type. Not part of the consumer-facing provider API.
void register_accessibility_provider(View& root, void* handle);
void unregister_accessibility_provider(void* handle);
} // namespace detail

/// Service any pending accessibility IPC for this handle. On Linux AT-SPI the
/// registry / screen reader calls methods on the exported objects over D-Bus;
/// those calls hang the assistive tech unless the host pumps periodically. A
/// host with an event loop should call this each frame or on a short timer.
///
/// No-op on platforms whose accessibility runs callback-driven on the OS side
/// (macOS / iOS NSAccessibility, Windows UIA, Android TalkBack) and on a null /
/// sentinel handle. Cheap when no assistive tech is connected.
void accessibility_pump(void* handle);

// ── Event-raising surface ────────────────────────────────────────────────
//
// Widgets call these when their accessibility-relevant state changes so
// the platform provider can raise the matching OS event. A no-op on
// platforms that have no provider attached (or no accessibility clients
// listening). Safe to call from the UI thread — the implementation is
// cheap when no assistive tech is active.
//
// The `handle` is the opaque returned by init_accessibility().

/// Notify the provider that a View's access_value has changed. On
/// Windows this raises UIA_AutomationPropertyChangedEvent(UIA_ValueValueProperty).
/// On Linux AT-SPI this emits object::property-change::accessible-value.
/// On macOS/iOS this forwards to the NSAccessibility/UIAccessibility
/// notification APIs on the view side.
void notify_accessibility_value_changed(void* handle, View& target);

/// Notify the provider that focus moved to a different View. On Windows
/// this raises UIA_AutomationFocusChangedEventId. On Linux AT-SPI this
/// emits object::state-changed::focused (true on focus, false on blur).
void notify_accessibility_focus_changed(void* handle, View& target);

/// Notify the provider that a View's accessible name or role changed
/// (e.g. a button's label was updated). Fires UIA_AutomationPropertyChangedEvent
/// for Name / LocalizedControlType; AT-SPI object::property-change.
void notify_accessibility_name_changed(void* handle, View& target);

#if defined(__linux__) && !defined(__ANDROID__)
/// Linux AT-SPI: this application's connection to the desktop's screen readers.
struct AccessibilityConnection;

/// Linux AT-SPI: the part of init_accessibility() that waits for the desktop,
/// for seconds when it is slow or hangs. It uses no View, so a host may call it
/// on another thread, and then wait longer for a registry that has yet to start.
/// Returns nullptr when the desktop has no accessibility bus.
std::shared_ptr<AccessibilityConnection> connect_accessibility(int registry_timeout_ms = 5000);

/// Linux AT-SPI: the rest of init_accessibility(), which does not wait. Call it
/// on the root's UI thread, soon after `connection` was made: the screen reader
/// waits for its answers from then on. The handle is the one init_accessibility()
/// returns, also for a null `connection`.
void* init_accessibility_connected(View& root,
                                   std::shared_ptr<AccessibilityConnection> connection);

/// Linux AT-SPI: tell the provider where the window's top-left sits on screen
/// and how the root view sits in the window (window position = root position *
/// `scale` + (`offset_x`, `offset_y`); scale 1 and offset 0 when the root fills
/// the window), so Component calls report the geometry users see. Until a host
/// calls this, a screen-coordinate request fails with NotSupported. A no-op on a
/// null or sentinel handle.
void accessibility_set_window_geometry(void* handle, int screen_x, int screen_y, float scale,
                                       float offset_x, float offset_y);

/// TEST-ONLY (Linux AT-SPI). Build the same accessible-object tree the
/// production provider exports, but on the plain SESSION bus rather than the
/// desktop a11y bus — so a loopback test under a headless `dbus-run-session`
/// (which has no org.a11y.Bus) can act as an AT-SPI client and call
/// Accessible.GetChildren / Component.GetExtents on the exported objects. The
/// returned handle works with accessibility_pump() and shutdown_accessibility();
/// `out_bus_name` receives the server's unique bus name so the client can
/// address us. Returns nullptr when no session bus is reachable. Never used in
/// production code paths.
void* init_accessibility_on_session_bus_for_test(View& root,
                                                 std::string* out_bus_name);
#endif

} // namespace vellum::view
