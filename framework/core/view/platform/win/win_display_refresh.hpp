#pragma once

// Paces a window's frames with the display instead of a Windows timer, which
// counts in steps of about 15.6 ms.

#include <vellum/platform/win32_sane.hpp>

#include <dwmapi.h>

#include <chrono>
#include <condition_variable>
#include <mutex>
#include <system_error>
#include <thread>

#if defined(_MSC_VER)
#pragma comment(lib, "dwmapi")
#endif

namespace vellum::view::detail {

// A thread that waits for the desktop compositor and posts one message per
// refresh to the window. The next message is posted only after frame_done(), so
// a busy window never has more than one waiting. The compositor runs at the
// rate of one display; a window on another display follows that rate too.
//
// All members except run() belong to the window's thread.
class DisplayRefresh {
public:
    using Clock = std::chrono::steady_clock;

    DisplayRefresh() = default;
    DisplayRefresh(const DisplayRefresh&) = delete;
    DisplayRefresh& operator=(const DisplayRefresh&) = delete;
    ~DisplayRefresh() { stop(); }

    // Starts paused. The message's wParam names this start, for is_current();
    // its lParam is 1 when the compositor cannot be waited for any more.
    bool start(HWND window, UINT message) {
        stop();
        stopping_ = active_ = pending_ = false;
        ++run_;
        try {
            thread_ = std::thread([this, window, message, id = run_] { run(window, message, id); });
        } catch (const std::system_error&) {
            return false;
        }
        return true;
    }

    // Waits for the thread, which takes no longer than one refresh.
    void stop() noexcept {
        if (!thread_.joinable()) return;
        {
            std::lock_guard lock(mutex_);
            stopping_ = true;
        }
        wake_.notify_all();
        thread_.join();
    }

    // Returns whether messages will come.
    bool resume() {
        if (!thread_.joinable()) return false;
        {
            std::lock_guard lock(mutex_);
            active_ = true;
            pending_ = false;
        }
        wake_.notify_all();
        return true;
    }

    void pause() {
        std::lock_guard lock(mutex_);
        active_ = false;
    }

    void frame_done() {
        {
            std::lock_guard lock(mutex_);
            pending_ = false;
        }
        wake_.notify_all();
    }

    // False for a message left in the queue by an earlier start.
    bool is_current(WPARAM id) const { return thread_.joinable() && id == run_; }

    // How long the message that is being handled stood in the queue.
    Clock::duration waited() {
        std::lock_guard lock(mutex_);
        return Clock::now() - posted_at_;
    }

private:
    // The wait may return at once where no display is connected.
    static constexpr std::chrono::milliseconds shortest_refresh{4};

    void run(HWND window, UINT message, WPARAM id) {
        std::unique_lock lock(mutex_);
        while (true) {
            wake_.wait(lock, [this] { return stopping_ || (active_ && !pending_); });
            if (stopping_) return;
            lock.unlock();
            const bool waited = DwmFlush() == S_OK;
            lock.lock();
            if (!waited) {
                PostMessageW(window, message, id, 1);
                return;
            }
            if (wake_.wait_until(lock, posted_at_ + shortest_refresh, [this] { return stopping_; }))
                return;
            if (!active_ || pending_) continue;
            posted_at_ = Clock::now();
            pending_ = PostMessageW(window, message, id, 0) != FALSE;
        }
    }

    std::thread thread_;
    WPARAM run_ = 0;
    std::mutex mutex_;
    std::condition_variable wake_;
    bool stopping_ = false;
    bool active_ = false;
    bool pending_ = false;
    Clock::time_point posted_at_{};
};

} // namespace vellum::view::detail
