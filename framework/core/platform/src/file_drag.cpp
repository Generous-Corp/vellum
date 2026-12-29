// Outbound file drags: request validation, the recorder seam and the
// operation mapping. The system drag lives in platform/mac/file_drag_mac.mm.

#include <vellum/platform/file_drag.hpp>

#include <cstdlib>
#include <filesystem>
#include <memory>
#include <mutex>
#include <utility>

namespace vellum::platform {

namespace detail {
// Platform half (file_drag_mac.mm; a stub elsewhere). `request.paths` holds
// only existing files.
FileDragError begin_native_file_drag(MainThreadScope::Handle handle, NativeViewHandle view,
                                     const FileDragRequest& request,
                                     std::function<void(FileDragEnd)> on_end,
                                     void* triggering_event);
} // namespace detail

namespace {

// NSDragOperation values; the macOS backend checks them against AppKit.
constexpr unsigned kNativeCopy = 1u;
constexpr unsigned kNativeMove = 16u;
constexpr unsigned kNativeDelete = 32u;

// The mutex guards only the pointer. The callable is built, copied and
// destroyed outside it, because any of those can run user code that re-enters
// set_file_drag_recorder().
using SharedRecorder = std::shared_ptr<const FileDragRecorder>;

// Main thread only, as every system drag is. One for the whole process: the
// shared key in shared_drag_storage() carries its layout version and size.
struct SystemDrag {
    std::uint64_t claim = 0; // 0: none
    std::chrono::steady_clock::time_point moved;
    std::int64_t press = 0;
    std::chrono::steady_clock::time_point settled; // no drag starts before this
    std::uint64_t last_claim = 0;
    std::uint64_t held = 0;
};

SystemDrag& system_drag() {
    static SystemDrag* shared =
        static_cast<SystemDrag*>(detail::shared_drag_storage(sizeof(SystemDrag)));
    return *shared;
}

std::mutex g_recorder_mutex;
SharedRecorder g_recorder;

} // namespace

namespace detail {

bool drag_test_switch(const char* name) noexcept {
#if defined(VELLUM_DRAG_TEST_SWITCHES)
    const char* value = std::getenv(name);
    return value != nullptr && value[0] == '1';
#else
    (void)name;
    return false;
#endif
}

std::chrono::milliseconds drag_settle() noexcept {
#if defined(VELLUM_DRAG_TEST_SWITCHES)
    if (const char* value = std::getenv("VELLUM_TEST_DRAG_SETTLE_MS"))
        return std::chrono::milliseconds(std::atoi(value));
#endif
    return system_drag_settle;
}

DragHoldTimes& drag_hold_times() noexcept {
    static DragHoldTimes times;
    return times;
}

std::uint64_t next_held_drag() {
    return ++system_drag().held;
}

bool is_newest_held_drag(std::uint64_t held) {
    return held == system_drag().held;
}

std::chrono::steady_clock::duration system_drag_wait(std::chrono::steady_clock::time_point now) {
    if (drag_test_switch("VELLUM_TEST_DRAG_NO_WAIT") || system_drag().claim != 0 ||
        now >= system_drag().settled)
        return {};
    return system_drag().settled - now;
}

std::uint64_t claim_system_drag(std::chrono::steady_clock::time_point now, std::int64_t press) {
    SystemDrag& drag = system_drag();
    const bool unguarded = drag_test_switch("VELLUM_TEST_DRAG_NO_WAIT");
    if (now < system_drag().settled && !unguarded)
        return 0;
    if (system_drag().claim != 0 && !unguarded) {
        const auto still = now - system_drag().moved;
        if (still < system_drag_expiry ||
            (press == system_drag().press && still < system_drag_press_expiry))
            return 0;
    }
    drag.claim = ++drag.last_claim;
    drag.moved = now;
    drag.press = press;
    drag.settled = {};
    return drag.claim;
}

void refresh_system_drag(std::uint64_t claim, std::chrono::steady_clock::time_point now) {
    if (claim != 0 && claim == system_drag().claim)
        system_drag().moved = now;
}

void end_system_drag(std::uint64_t claim, std::chrono::steady_clock::time_point now) {
    if (claim != 0 && claim == system_drag().claim) {
        system_drag().claim = 0;
        system_drag().settled = now + drag_settle();
    }
}

void release_system_drag(std::uint64_t claim) {
    if (claim != 0 && claim == system_drag().claim)
        system_drag().claim = 0;
}

} // namespace detail

const char* to_string(DragOperation operation) noexcept {
    switch (operation) {
    case DragOperation::none:
        return "none";
    case DragOperation::copy:
        return "copy";
    case DragOperation::move:
        return "move";
    }
    return "unknown";
}

const char* to_string(FileDragError error) noexcept {
    switch (error) {
    case FileDragError::none:
        return "none";
    case FileDragError::no_paths:
        return "no_paths";
    case FileDragError::missing_file:
        return "missing_file";
    case FileDragError::not_in_drag_event:
        return "not_in_drag_event";
    case FileDragError::no_window:
        return "no_window";
    case FileDragError::unavailable:
        return "unavailable";
    }
    return "unknown";
}

unsigned native_drag_mask(unsigned allowed) noexcept {
    unsigned mask = 0;
    if (allowed & drag_copy)
        mask |= kNativeCopy;
    if (allowed & drag_move)
        mask |= kNativeMove;
    return mask;
}

DragOperation drag_operation_from_native(unsigned native_operation) noexcept {
    if (native_operation & (kNativeMove | kNativeDelete))
        return DragOperation::move;
    if (native_operation & kNativeCopy)
        return DragOperation::copy;
    return DragOperation::none;
}

void set_file_drag_recorder(FileDragRecorder recorder) {
    SharedRecorder next =
        recorder ? std::make_shared<const FileDragRecorder>(std::move(recorder)) : nullptr;
    {
        std::lock_guard<std::mutex> lock(g_recorder_mutex);
        g_recorder.swap(next);
    }
    // `next` now owns the previous recorder; it is released here, unlocked.
}

FileDragError begin_file_drag(MainThreadScope& scope, NativeViewHandle view,
                              const FileDragRequest& request,
                              std::function<void(FileDragEnd)> on_end, void* triggering_event) {
    if (request.paths.empty())
        return FileDragError::no_paths;
    FileDragRequest existing = request;
    existing.paths.clear();
    for (const auto& path : request.paths) {
        std::error_code ec;
        if (!path.empty() && std::filesystem::exists(path, ec))
            existing.paths.push_back(path);
    }
    if (existing.paths.empty())
        return FileDragError::missing_file;
    if (existing.image) {
        const auto& image = *existing.image;
        if (image.width <= 0 || image.height <= 0 || image.scale <= 0 ||
            image.rgba.size() !=
                static_cast<std::size_t>(image.width) * static_cast<std::size_t>(image.height) * 4u)
            return FileDragError::unavailable;
    }

    SharedRecorder recorder;
    {
        std::lock_guard<std::mutex> lock(g_recorder_mutex);
        recorder = g_recorder;
    }
    MainThreadScope::Handle handle = scope.handle();
    if (recorder) {
        const DragOperation operation = (*recorder)(existing);
        handle.post([on_end = std::move(on_end), operation] {
            if (on_end)
                on_end(FileDragEnd{operation, 0, 0});
        });
        return FileDragError::none;
    }
    return detail::begin_native_file_drag(handle, view, existing, std::move(on_end),
                                          triggering_event);
}

} // namespace vellum::platform
