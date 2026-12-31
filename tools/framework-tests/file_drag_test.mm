// Outbound file drags: request validation, recorder delivery and the operation
// mapping, compiled directly from framework/core/platform/src/file_drag.cpp and
// its stub backend so the system drag is never started.

#include "framework_test.hpp"

#include <vellum/platform/file_drag.hpp>
#include <vellum/platform/main_thread.hpp>

#include <CoreFoundation/CoreFoundation.h>
#include <unistd.h>

#include <atomic>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <thread>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <functional>
#include <string>

namespace {

using namespace vellum::platform;
using namespace std::chrono_literals;

bool pump_until(const std::function<bool()>& ready, std::chrono::milliseconds timeout) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (!ready() && std::chrono::steady_clock::now() < deadline)
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.01, true);
    return ready();
}

// A real file for the "exists" check; removed on destruction.
struct TempFile {
    std::string path;
    TempFile() {
        char name[] = "/tmp/vellum-file-drag-XXXXXX";
        const int fd = ::mkstemp(name);
        if (fd >= 0)
            ::close(fd);
        path = name;
    }
    ~TempFile() { std::remove(path.c_str()); }
};

DragImage image(int w, int h, float scale = 2.0f) {
    DragImage img;
    img.width = w;
    img.height = h;
    img.scale = scale;
    img.rgba.assign(static_cast<std::size_t>(w) * static_cast<std::size_t>(h) * 4u, 0);
    return img;
}

// Fails the process instead of hanging when the recorder mutex deadlocks: a
// stuck main thread cannot report, so the watchdog does.
class DeadlockWatchdog {
public:
    explicit DeadlockWatchdog(std::chrono::milliseconds limit, const char* what)
        : thread_([this, limit, what] {
              std::unique_lock<std::mutex> lock(mutex_);
              if (!cv_.wait_for(lock, limit, [this] { return done_; })) {
                  std::fprintf(stderr, "FAIL: %s deadlocked (no progress in %lld ms)\n", what,
                               static_cast<long long>(limit.count()));
                  std::fflush(stderr);
                  std::_Exit(1);
              }
          }) {}
    ~DeadlockWatchdog() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            done_ = true;
        }
        cv_.notify_all();
        thread_.join();
    }

private:
    std::mutex mutex_;
    std::condition_variable cv_;
    bool done_ = false;
    std::thread thread_;
};

struct RecorderGuard {
    ~RecorderGuard() { set_file_drag_recorder({}); }
};

FRAMEWORK_TEST(error_and_operation_names_are_stable) {
    CHECK(std::strcmp(to_string(FileDragError::none), "none") == 0);
    CHECK(std::strcmp(to_string(FileDragError::no_paths), "no_paths") == 0);
    CHECK(std::strcmp(to_string(FileDragError::missing_file), "missing_file") == 0);
    CHECK(std::strcmp(to_string(FileDragError::not_in_drag_event), "not_in_drag_event") == 0);
    CHECK(std::strcmp(to_string(FileDragError::no_window), "no_window") == 0);
    CHECK(std::strcmp(to_string(FileDragError::unavailable), "unavailable") == 0);
    CHECK(std::strcmp(to_string(DragOperation::none), "none") == 0);
    CHECK(std::strcmp(to_string(DragOperation::copy), "copy") == 0);
    CHECK(std::strcmp(to_string(DragOperation::move), "move") == 0);
}

FRAMEWORK_TEST(native_operation_mapping) {
    CHECK(native_drag_mask(0) == 0u);
    CHECK(native_drag_mask(drag_copy) == 1u);
    CHECK(native_drag_mask(drag_move) == 16u);
    CHECK(native_drag_mask(drag_copy | drag_move) == 17u);
    CHECK(drag_operation_from_native(0) == DragOperation::none);
    CHECK(drag_operation_from_native(1) == DragOperation::copy);
    CHECK(drag_operation_from_native(2) == DragOperation::copy); // link
    CHECK(drag_operation_from_native(4) == DragOperation::copy); // generic, REAPER's answer
    CHECK(drag_operation_from_native(8) == DragOperation::copy); // private
    CHECK(drag_operation_from_native(16) == DragOperation::move);
    CHECK(drag_operation_from_native(32) == DragOperation::move); // Trash counts as a move
    CHECK(drag_operation_from_native(1 | 16) == DragOperation::move);
}

FRAMEWORK_TEST(one_system_drag_at_a_time_until_it_ends_or_expires) {
    using detail::claim_system_drag;
    using detail::refresh_system_drag;
    using detail::release_system_drag;
    constexpr auto expiry = detail::system_drag_expiry;
    const auto start = std::chrono::steady_clock::time_point{} + std::chrono::hours(1);
    const auto first = claim_system_drag(start, 1);
    CHECK(first != 0);
    CHECK(claim_system_drag(start + 100ms, 2) == 0); // still ending
    release_system_drag(first);
    const auto second = claim_system_drag(start + 200ms, 2);
    CHECK(second != 0);
    // A drag held far past the expiry still blocks while it keeps moving.
    refresh_system_drag(second, start + 60s);
    CHECK(claim_system_drag(start + 60s + expiry - 1ms, 3) == 0);
    // Held still, its own press cannot start another for much longer.
    CHECK(claim_system_drag(start + 70s, 2) == 0);
    // A lost end report must not disable dragging for good.
    const auto third = claim_system_drag(start + 60s + expiry, 3);
    CHECK(third != 0);
    // The expired drag's late reports say nothing about the newer one.
    release_system_drag(second);
    refresh_system_drag(second, start + 1000s);
    CHECK(claim_system_drag(start + 60s + expiry + 1ms, 4) == 0);
    // Nor is one press's long block endless, should every press share a number.
    const auto fourth = claim_system_drag(start + 60s + expiry + detail::system_drag_press_expiry, 3);
    CHECK(fourth != 0);
    release_system_drag(third);
    CHECK(claim_system_drag(start + 60s + expiry + detail::system_drag_press_expiry + 1ms, 5) == 0);
    release_system_drag(fourth);
    const auto last = claim_system_drag(start + 2000s, 5);
    CHECK(last != 0);
    // A reported end frees the next one at once.
    release_system_drag(last);
    CHECK(!detail::drag_test_switch("VELLUM_TEST_DRAG_NO_WAIT")); // not a test-switch build
    const auto after = claim_system_drag(start + 2000s, 6);
    CHECK(after != 0);
    release_system_drag(after);
}

FRAMEWORK_TEST(a_lost_end_blocks_a_new_press_3s_and_the_same_press_30s) {
    using detail::claim_system_drag;
    CHECK(detail::system_drag_expiry == std::chrono::seconds(3));
    CHECK(detail::system_drag_press_expiry == std::chrono::seconds(30));
    const auto start = std::chrono::steady_clock::time_point{} + std::chrono::hours(5);
    CHECK(claim_system_drag(start, 7) != 0); // its end never comes
    CHECK(claim_system_drag(start + 2999ms, 8) == 0);
    CHECK(claim_system_drag(start + 29999ms, 7) == 0);
    const auto next = claim_system_drag(start + 3s, 8);
    CHECK(next != 0);
    detail::release_system_drag(next);
    CHECK(claim_system_drag(start + 100s, 9) != 0);
    const auto again = claim_system_drag(start + 130s, 9);
    CHECK(again != 0);
    detail::release_system_drag(again);
}

FRAMEWORK_TEST(request_validation_refuses_before_any_drag_starts) {
    RecorderGuard guard;
    MainThreadScope scope;
    std::atomic<int> recorded{0};
    set_file_drag_recorder([&](const FileDragRequest&) {
        ++recorded;
        return DragOperation::copy;
    });
    FileDragRequest request;
    CHECK(begin_file_drag(scope, nullptr, request, {}) == FileDragError::no_paths);
    request.paths = {"", "/nonexistent/vellum-file-drag-test"};
    CHECK(begin_file_drag(scope, nullptr, request, {}) == FileDragError::missing_file);

    TempFile file;
    request.paths = {file.path};
    for (const DragImage& bad : {image(0, 4), image(4, 0), image(4, 4, 0.0f), image(4, 4, -1.0f),
                                 }) {
        request.image = bad;
        CHECK(begin_file_drag(scope, nullptr, request, {}) == FileDragError::unavailable);
    }
    DragImage short_buffer = image(4, 4);
    short_buffer.rgba.pop_back();
    request.image = short_buffer;
    CHECK(begin_file_drag(scope, nullptr, request, {}) == FileDragError::unavailable);
    CHECK(recorded == 0);
}

FRAMEWORK_TEST(a_recorded_drag_receives_only_existing_paths_and_reports_its_operation) {
    RecorderGuard guard;
    MainThreadScope scope;
    TempFile file;
    FileDragRequest seen;
    set_file_drag_recorder([&](const FileDragRequest& request) {
        seen = request;
        return DragOperation::move;
    });
    FileDragRequest request;
    request.paths = {"/nonexistent/vellum-file-drag-test", file.path, ""};
    request.allowed = drag_copy | drag_move;
    request.image = image(2, 2);
    std::atomic<bool> ended{false};
    FileDragEnd end{DragOperation::none, 1, 1};
    CHECK(begin_file_drag(scope, nullptr, request, [&](FileDragEnd e) {
        end = e;
        ended = true;
    }) == FileDragError::none);
    CHECK(seen.paths.size() == 1);
    CHECK(seen.paths.size() == 1 && seen.paths[0] == file.path);
    CHECK(seen.allowed == (drag_copy | drag_move));
    CHECK(seen.image.has_value());
    // The end callback is delivered on the main thread, not inline.
    CHECK(!ended.load());
    CHECK(pump_until([&] { return ended.load(); }, 2s));
    CHECK(end.operation == DragOperation::move);
    CHECK(end.screen_x == 0 && end.screen_y == 0);
}

FRAMEWORK_TEST(without_a_recorder_the_backend_decides_and_the_stub_is_unavailable) {
    MainThreadScope scope;
    TempFile file;
    FileDragRequest request;
    request.paths = {file.path};
    std::atomic<bool> ended{false};
    CHECK(begin_file_drag(scope, nullptr, request, [&](FileDragEnd) { ended = true; }) ==
          FileDragError::unavailable);
    CHECK(!pump_until([&] { return ended.load(); }, 100ms));
}

// The recorder re-enters set_file_drag_recorder() from every place the
// platform layer touches the callable: while it runs, when it is copied and
// when it is destroyed. None of those may happen under the recorder mutex.
struct ReentrantSentinel {
    DragOperation result = DragOperation::copy;
    ~ReentrantSentinel() { set_file_drag_recorder({}); }
};

FRAMEWORK_TEST(a_recorder_may_replace_itself_while_it_runs) {
    RecorderGuard guard;
    DeadlockWatchdog watchdog(10s, "a recorder replacing itself while it runs");
    MainThreadScope scope;
    TempFile file;
    std::atomic<int> calls{0};
    set_file_drag_recorder([&](const FileDragRequest&) {
        ++calls;
        set_file_drag_recorder([](const FileDragRequest&) { return DragOperation::none; });
        return DragOperation::move;
    });
    FileDragRequest request;
    request.paths = {file.path};
    std::atomic<bool> ended{false};
    FileDragEnd end{DragOperation::none, 1, 1};
    CHECK(begin_file_drag(scope, nullptr, request, [&](FileDragEnd e) {
        end = e;
        ended = true;
    }) == FileDragError::none);
    CHECK(calls == 1);
    CHECK(pump_until([&] { return ended.load(); }, 2s));
    CHECK(end.operation == DragOperation::move);
}

FRAMEWORK_TEST(replacing_a_recorder_whose_destructor_reenters_does_not_deadlock) {
    RecorderGuard guard;
    DeadlockWatchdog watchdog(10s, "replacing a recorder whose destructor re-enters");
    auto sentinel = std::make_shared<ReentrantSentinel>();
    set_file_drag_recorder([sentinel](const FileDragRequest&) { return sentinel->result; });
    sentinel.reset(); // the installed recorder is now the last owner
    std::atomic<int> replacement_calls{0};
    // Destroying the old recorder runs set_file_drag_recorder({}), so the
    // replacement is itself cleared; the call only has to return.
    set_file_drag_recorder([&](const FileDragRequest&) {
        ++replacement_calls;
        return DragOperation::copy;
    });
    CHECK(replacement_calls == 0);
}

struct ReentrantCopy {
    std::shared_ptr<std::atomic<bool>> armed;
    ReentrantCopy(const ReentrantCopy& other) : armed(other.armed) {
        if (armed->load())
            set_file_drag_recorder({});
    }
    explicit ReentrantCopy(std::shared_ptr<std::atomic<bool>> flag) : armed(std::move(flag)) {}
    DragOperation operator()(const FileDragRequest&) const { return DragOperation::copy; }
};

FRAMEWORK_TEST(taking_a_recorder_snapshot_does_not_copy_the_callable_under_the_lock) {
    RecorderGuard guard;
    DeadlockWatchdog watchdog(10s, "snapshotting a recorder whose copy constructor re-enters");
    MainThreadScope scope;
    TempFile file;
    auto armed = std::make_shared<std::atomic<bool>>(false);
    set_file_drag_recorder(ReentrantCopy(armed));
    armed->store(true); // from here on, any copy of the callable re-enters
    FileDragRequest request;
    request.paths = {file.path};
    std::atomic<bool> ended{false};
    CHECK(begin_file_drag(scope, nullptr, request, [&](FileDragEnd) { ended = true; }) ==
          FileDragError::none);
    CHECK(pump_until([&] { return ended.load(); }, 2s));
    armed->store(false);
}

} // namespace

int main() {
    return framework_test::run_all();
}
