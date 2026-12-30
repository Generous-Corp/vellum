#pragma once

/// @file file_drag.hpp
/// Outbound file drags: drag existing files out of an editor into Finder, a
/// DAW timeline or any other drop target.
///
/// Call begin_file_drag() while handling a pointer-down or pointer-drag
/// event; the operating system anchors the drag to that event and takes over
/// from there. The files must already exist (this is a file-URL drag, not a
/// file promise). When the drag ends, `on_end` reports what the destination
/// did, once, on the main thread, unless the MainThreadScope is gone by then.
///
/// On macOS no drag is started while this binary's earlier drag has not
/// reported its end. The system sometimes never reports it (a process that could
/// have received the drag exiting during it is one way), so it stops blocking
/// detail::system_drag_expiry after the drag last moved, or for the press that
/// started it detail::system_drag_press_expiry, so a drag held still keeps its
/// own press from starting another. A view that starts a
/// drag from on_mouse_drag says so with View::wants_immediate_drag(), so that
/// the drag starts while the button is still held.
///
/// A recorder installed with set_file_drag_recorder() replaces the operating
/// system's drag, so tests and automation can start a drag without a real
/// pointer event and observe exactly what would have been dragged.

#include <vellum/platform/main_thread.hpp>
#include <vellum/platform/native_handle.hpp>

#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#if !defined(_WIN32)
#include <dlfcn.h>
#endif
#include <optional>
#include <string>
#include <vector>

namespace vellum::platform {

/// Operations a drag offers its destination (a bit set).
enum DragOperationBits : unsigned {
    drag_copy = 1u,
    drag_move = 2u,
};

/// What the destination did with the files.
enum class DragOperation { none, copy, move };

/// Short stable name ("none", "copy", "move").
const char* to_string(DragOperation operation) noexcept;

/// The picture under the pointer during the drag. Without one the files'
/// icons are used.
struct DragImage {
    int width = 0;  ///< pixels
    int height = 0; ///< pixels
    /// Premultiplied RGBA, row-major, width * height * 4 bytes.
    std::vector<std::uint8_t> rgba;
    /// Pixels per point.
    float scale = 2.0f;
    /// The point of the image held under the pointer, in points from its
    /// top-left corner.
    float hotspot_x = 0, hotspot_y = 0;
};

struct FileDragRequest {
    std::vector<std::string> paths;
    unsigned allowed = drag_copy;
    std::optional<DragImage> image;
    /// Where the drag starts, in the view's points from its top-left corner.
    /// A system drag anchors to the triggering event's location instead; a
    /// recorder receives this as given.
    float origin_x = 0, origin_y = 0;
};

enum class FileDragError {
    none,
    /// The request named no files.
    no_paths,
    /// None of the named files exists.
    missing_file,
    /// The triggering event is not a mouse-down or mouse-drag in the view's
    /// window, so the system has nothing to anchor the drag to.
    not_in_drag_event,
    /// The view is not in a window.
    no_window,
    /// No view, an image that does not match its size, or no native drag on
    /// this platform.
    unavailable,
};

/// Short stable name ("none", "no_paths", ...).
const char* to_string(FileDragError error) noexcept;

struct FileDragEnd {
    DragOperation operation = DragOperation::none;
    /// Where the drag ended, in screen points (top-left origin of the main
    /// screen); zero for a recorded drag.
    float screen_x = 0, screen_y = 0;
};

/// Start dragging `request.paths` (those that exist) out of `view` (an
/// NSView* on macOS). `triggering_event` is the NSEvent* being handled, or
/// nullptr for the application's current event. Returns none when the drag
/// started (or was recorded). Main thread only.
///
/// When the mouse button is already up, returns none, starts nothing and reports
/// DragOperation::none to `on_end` on a later run loop turn. A request made while
/// the previous drag settles also returns none: it starts after the settle time
/// if the button is still down and no newer request replaced it, and otherwise
/// reports DragOperation::none the same way.
FileDragError begin_file_drag(MainThreadScope& scope, NativeViewHandle view,
                              const FileDragRequest& request,
                              std::function<void(FileDragEnd)> on_end,
                              void* triggering_event = nullptr);

/// While set, begin_file_drag() records the request (with only the paths that
/// exist) instead of starting a system drag, needs no pointer event or
/// window, and reports the operation the recorder returns. An empty function
/// restores system drags.
using FileDragRecorder = std::function<DragOperation(const FileDragRequest& request)>;
void set_file_drag_recorder(FileDragRecorder recorder);

/// The system drag-operation mask (macOS NSDragOperation bits) offered for
/// `allowed`.
unsigned native_drag_mask(unsigned allowed) noexcept;
/// The operation a system drag-operation value reports. A drop on the Trash
/// (delete) counts as a move.
DragOperation drag_operation_from_native(unsigned native_operation) noexcept;

namespace detail {
#if !defined(_WIN32)
/// Keeps the image holding `address` loaded until the process exits. A block
/// queued for later (the release that follows a file drag) cannot be withdrawn,
/// so the code it runs must still be there. macOS already never unloads an
/// image with Objective-C classes; this does not rely on it.
inline bool keep_binary_loaded(const void* address) noexcept {
    Dl_info info{};
    if (dladdr(address, &info) == 0 || info.dli_fname == nullptr)
        return false;
    // Never closed: the reference is the point.
    return dlopen(info.dli_fname, RTLD_LAZY | RTLD_NOLOAD | RTLD_NODELETE) != nullptr;
}
#endif
/// How long after its last movement a system drag that never reports its end
/// blocks the next one.
inline constexpr std::chrono::seconds system_drag_expiry{3};
/// The same for a request from the press that started the drag (its events'
/// eventNumber): that drag is likelier still held than lost.
inline constexpr std::chrono::seconds system_drag_press_expiry{30};
/// How long after a drag reports its end the next one still waits. AppKit reports
/// the end before it has finished with the session; this is a margin, not a
/// documented figure.
inline constexpr std::chrono::milliseconds system_drag_settle{250};
/// The settle time in use: system_drag_settle, or in a test-switch build the
/// milliseconds in VELLUM_TEST_DRAG_SETTLE_MS.
std::chrono::milliseconds drag_settle() noexcept;
/// How long what a drag holds is kept: after its end is reported, and at most
/// from its start when no end ever comes. Tests shorten both.
struct DragHoldTimes {
    std::chrono::milliseconds linger{5000};
    std::chrono::milliseconds limit{60000};
};
DragHoldTimes& drag_hold_times() noexcept;
/// macOS: the session and items of one drag, retained because the system may
/// still message them after it reports the end. The view and its window are
/// NOT held (test-switch builds can, with VELLUM_TEST_DRAG_HOLD_VIEW): the
/// window belongs to the host.
class DragHold;
/// Retains them until drop(), and in any case no longer than
/// drag_hold_times().limit. `session` is an NSDraggingSession*, `items` an
/// NSArray*, `view` an NSView*.
std::shared_ptr<DragHold> hold_drag_objects(void* session, void* items, void* view);
void drop_drag_objects(DragHold* hold) noexcept;
/// Zeroed storage shared by every copy of this code in the process (two
/// plug-ins may each load their own), for the one-drag-at-a-time mark.
void* shared_drag_storage(std::size_t bytes);
/// Claims the process's one system drag and returns its number, or 0 while an
/// earlier one has not reported its end or is still within the settle time. The system may still be ending a drag
/// (sliding the image back) when the user starts the next.
std::uint64_t claim_system_drag(std::chrono::steady_clock::time_point now, std::int64_t press);
/// How much of the settle time is left, or zero. A request inside it is held
/// back and started afterwards, not refused.
std::chrono::steady_clock::duration system_drag_wait(std::chrono::steady_clock::time_point now);
/// Numbers a held-back request; only the newest one may still start.
std::uint64_t next_held_drag();
bool is_newest_held_drag(std::uint64_t held);
/// Whether a test build turned one of the drag safeguards off by setting the
/// named environment variable. Always false unless compiled with
/// VELLUM_DRAG_TEST_SWITCHES, which no release is.
bool drag_test_switch(const char* name) noexcept;
/// Drag `claim` moved. Ignored unless it still holds the claim.
void refresh_system_drag(std::uint64_t claim, std::chrono::steady_clock::time_point now);
/// The system reported that drag `claim` ended: the next one may start after
/// system_drag_settle. Ignored unless it still holds the claim.
void end_system_drag(std::uint64_t claim, std::chrono::steady_clock::time_point now);
/// Drag `claim` never started. Ignored unless it still holds the claim.
void release_system_drag(std::uint64_t claim);
/// macOS: whether `event` (an NSEvent*) can anchor a drag from `view`: a
/// mouse-down or mouse-drag in the view's window.
bool drag_event_anchors(NativeViewHandle view, void* event);
/// macOS: whether the mouse button of `event` is still down.
bool drag_button_down(void* event);
/// macOS: an NSImage (autoreleased) for `image`, sized in points; nullptr when
/// the pixel buffer does not match its size.
void* make_drag_image(const DragImage& image);
/// macOS: a drag source (retained, +1) offering native_drag_mask(allowed) and
/// calling `on_end` once when its session ends. Exposed for tests; the source
/// releases itself when the session ends.
void* make_file_drag_source(unsigned allowed, std::function<void(FileDragEnd)> on_end);
} // namespace detail

} // namespace vellum::platform
