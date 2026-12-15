// Outbound file drags: request validation, recorder delivery and the operation
// mapping, compiled directly from framework/core/platform/src/file_drag.cpp and
// its stub backend so the system drag is never started.

#include "framework_test.hpp"

#include <vellum/platform/file_drag.hpp>
#include <vellum/platform/main_thread.hpp>

#include <CoreFoundation/CoreFoundation.h>
#include <unistd.h>

#include <atomic>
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
    CHECK(drag_operation_from_native(16) == DragOperation::move);
    CHECK(drag_operation_from_native(32) == DragOperation::move); // Trash counts as a move
    CHECK(drag_operation_from_native(1 | 16) == DragOperation::move);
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

} // namespace

int main() {
    return framework_test::run_all();
}
