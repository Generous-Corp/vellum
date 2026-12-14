// A child's output written just before an input-channel session ends must still
// reach the line callback. The child prints a line and then answers on the
// input channel; the session ends the moment the answer arrives, so the line
// reached the pipe only microseconds earlier. A drain that stops with the
// session loses the line and lets a throwing callback go unnoticed.

#include "framework_test.hpp"

#include <vellum/platform/child_process.hpp>

#include <atomic>
#include <chrono>
#include <stdexcept>
#include <string_view>

#include <poll.h>
#include <unistd.h>

namespace {

using vellum::platform::ChildProcess;
using vellum::platform::ChildProcessInputChannel;
using vellum::platform::ProcessOptions;

} // namespace

FRAMEWORK_TEST(output_written_just_before_an_input_channel_session_ends_reaches_the_callback) {
    for (int round = 0; round < 25; ++round) {
        std::atomic<bool> callback_entered{false};
        ProcessOptions options;
        options.standard_input_timeout_ms = 2000;
        options.timeout_ms = 5000;
        options.on_stdout_line = [&](std::string_view) {
            callback_entered.store(true, std::memory_order_release);
            throw std::runtime_error("callback failure");
        };

        ChildProcess child;
        const bool started = child.start_with_standard_input_channel(
            "/bin/sh", {"-c", "printf 'late-line\\n'; printf x >&0"},
            [&](int, ChildProcessInputChannel channel,
                std::chrono::steady_clock::time_point deadline) {
                const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
                    deadline - std::chrono::steady_clock::now());
                pollfd waiting{static_cast<int>(channel.native_handle()), POLLIN, 0};
                if (::poll(&waiting, 1, static_cast<int>(remaining.count())) != 1)
                    return false;
                char answer = 0;
                return ::read(waiting.fd, &answer, 1) == 1 && answer == 'x';
            },
            options);

        // A lost line leaves the callback unentered and the session successful.
        CHECK(callback_entered.load(std::memory_order_acquire));
        CHECK(!started);
        CHECK(child.wait().was_cancelled);
    }
}

int main() {
    return framework_test::run_all();
}
