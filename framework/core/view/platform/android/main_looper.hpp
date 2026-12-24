#pragma once

// Runs MainThreadDispatcher work on the Android main thread, through one timer
// on its Looper that is set to the earliest task.

#include <vellum/events/main_thread_dispatcher.hpp>
#include <vellum/runtime/log.hpp>

#include <android/looper.h>
#include <sys/timerfd.h>
#include <unistd.h>

#include <chrono>
#include <cstdint>
#include <map>
#include <mutex>
#include <utility>

namespace vellum::view {

class MainLooperQueue final {
public:
    /// Call it on the main thread. Once it has worked, repeat calls change
    /// nothing, and a backend the app registered itself is kept.
    static void install() {
        static bool installed = false;
        if (installed || events::MainThreadDispatcher::has_backend()) return;
        // The Looper may call the queue until the process ends, so it is not freed.
        auto* queue = new MainLooperQueue;
        installed = queue->start();
        if (installed) return;
        delete queue;
        runtime::log_error("Android window host: MainThreadDispatcher has no backend, because the "
                           "host was not made on the main thread or its Looper took no timer");
    }

private:
    using Clock = std::chrono::steady_clock;  // CLOCK_MONOTONIC

    ~MainLooperQueue() {
        if (timer_ >= 0) close(timer_);
    }

    static bool on_main_thread() { return gettid() == getpid(); }

    bool start() {
        ALooper* looper = on_main_thread() ? ALooper_forThread() : nullptr;
        if (!looper) return false;
        timer_ = timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC | TFD_NONBLOCK);
        if (timer_ < 0 || ALooper_addFd(looper, timer_, ALOOPER_POLL_CALLBACK, ALOOPER_EVENT_INPUT,
                                        &MainLooperQueue::on_timer, this) != 1)
            return false;
        events::MainThreadDispatcher::register_backend({
            .post = [this](events::Task task) { return post(std::move(task), 0); },
            .is_main_thread = &on_main_thread,
            .post_after = [this](events::Task task, int delay_ms) {
                return post(std::move(task), delay_ms);
            },
        });
        return true;
    }

    bool post(events::Task task, int delay_ms) {
        if (!task) return false;
        std::lock_guard lock(mutex_);
        // Tasks due at the same moment keep the order they were posted in.
        tasks_.emplace(Clock::now() + std::chrono::milliseconds(delay_ms > 0 ? delay_ms : 0),
                       std::move(task));
        arm();
        return true;
    }

    void arm() {
        itimerspec when{};
        if (!tasks_.empty()) {
            const auto due = std::chrono::duration_cast<std::chrono::nanoseconds>(
                                 tasks_.begin()->first.time_since_epoch()).count();
            when.it_value = {static_cast<time_t>(due / 1'000'000'000),
                             static_cast<long>(due % 1'000'000'000)};
        }
        timerfd_settime(timer_, TFD_TIMER_ABSTIME, &when, nullptr);
    }

    static int on_timer(int timer, int, void* data) {
        std::uint64_t expirations = 0;
        [[maybe_unused]] const auto bytes = read(timer, &expirations, sizeof(expirations));
        static_cast<MainLooperQueue*>(data)->run_due();
        return 1;  // stay on the Looper
    }

    // Work posted by a task waits for the next turn of the Looper, so a task that
    // posts itself again cannot starve input and drawing. The dispatcher already
    // keeps a task's exceptions from leaving it.
    void run_due() {
        std::multimap<Clock::time_point, events::Task> due;
        {
            std::lock_guard lock(mutex_);
            const auto end = tasks_.upper_bound(Clock::now());
            while (tasks_.begin() != end) due.insert(due.end(), tasks_.extract(tasks_.begin()));
            arm();
        }
        for (auto& [when, task] : due) task();
    }

    int timer_ = -1;
    std::mutex mutex_;
    std::multimap<Clock::time_point, events::Task> tasks_;
};

}  // namespace vellum::view
