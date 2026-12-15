// Ported from Pulp test/test_platform_win32_main_thread.cpp (1caff65075).
// MainThreadScope and MainThreadTimer on Windows with no host run loop
// registered: a message-only window on the creating thread carries posts
// (PostMessage) and timers (SetTimer). The test thread pumps messages the way a
// host's UI thread does; nothing runs unless it does.

#include "framework_test.hpp"

#include <stdexcept>

// Catch2's REQUIRE stops the case at the first failure by throwing; so does
// this one. The runner counts the failure and reports the exception.
#define REQUIRE(...)                                                           \
    do {                                                                       \
        if (!(__VA_ARGS__)) {                                                  \
            ::framework_test::record_failure(#__VA_ARGS__, __FILE__, __LINE__); \
            throw std::runtime_error("REQUIRE failed");                        \
        }                                                                      \
    } while (false)
#define REQUIRE_FALSE(...) REQUIRE(!(__VA_ARGS__))

#include <vellum/platform/main_thread.hpp>

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <atomic>
#include <chrono>
#include <functional>
#include <thread>
#include <vector>

using namespace vellum::platform;
using std::chrono::milliseconds;

namespace {

// Dispatch this thread's messages until `done` holds or `limit` passes.
bool pump_until(const std::function<bool()>& done, milliseconds limit = milliseconds(3000)) {
    const auto deadline = std::chrono::steady_clock::now() + limit;
    for (;;) {
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        if (done())
            return true;
        if (std::chrono::steady_clock::now() >= deadline)
            return false;
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 5, QS_ALLINPUT);
    }
}

void pump_for(milliseconds span) {
    pump_until([] { return false; }, span);
}

// The fallback window, found the way a stray one would be: by class, among the
// message-only windows.
HWND find_fallback_window() {
    return FindWindowExW(HWND_MESSAGE, nullptr, detail::win32_fallback_class_name(), nullptr);
}

bool fallback_class_registered() {
    HMODULE module = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                           GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCWSTR>(&detail::win32_fallback_class_name), &module);
    WNDCLASSEXW info{};
    info.cbSize = sizeof info;
    return GetClassInfoExW(module, detail::win32_fallback_class_name(), &info) != 0;
}

// A host loop that only counts what it is asked to do.
class CountingLoop final : public HostRunLoop {
  public:
    bool on_ui_thread() const override {
        return std::this_thread::get_id() == ui_;
    }
    std::uint64_t add_timer(milliseconds, std::function<void()>) override {
        ++timers_added;
        return next_++;
    }
    void remove_timer(std::uint64_t) override {}

    int timers_added = 0;

  private:
    std::thread::id ui_ = std::this_thread::get_id();
    std::uint64_t next_ = 1;
};

} // namespace

FRAMEWORK_TEST(with_no_host_loop_a_timer_and_posts_run_in_order_on_the_creating_thread) {
    REQUIRE_FALSE(main_thread_supported());
    REQUIRE(find_fallback_window() == nullptr); // control: nothing before a scope
    const auto ui = std::this_thread::get_id();

    std::vector<int> order;
    std::vector<std::thread::id> threads;
    {
        MainThreadScope scope;
        REQUIRE(main_thread_supported());
        REQUIRE(is_main_thread());
        REQUIRE(find_fallback_window() != nullptr); // control: the fallback is the carrier

        int fires = 0;
        MainThreadTimer timer(scope, [&] {
            ++fires;
            threads.push_back(std::this_thread::get_id());
        });
        timer.fire_every(milliseconds(15));
        REQUIRE(timer.pending());

        std::atomic<bool> all_accepted{true};
        std::thread producer([&] {
            for (int i = 0; i < 20; ++i)
                if (!scope.post([&order, &threads, i] {
                        order.push_back(i);
                        threads.push_back(std::this_thread::get_id());
                    }))
                    all_accepted = false;
        });
        producer.join();
        REQUIRE(all_accepted.load());

        REQUIRE(pump_until([&] { return order.size() == 20 && fires >= 3; }));
        for (int i = 0; i < 20; ++i)
            REQUIRE(order[static_cast<std::size_t>(i)] == i);
        for (const auto& id : threads)
            REQUIRE(id == ui);
    }
}

FRAMEWORK_TEST(nothing_runs_until_the_owner_thread_pumps_and_other_threads_are_refused) {
    MainThreadScope scope;
    REQUIRE(main_thread_supported());

    std::atomic<int> ran{0};
    MainThreadTimer timer(scope, [&] { ++ran; });
    timer.fire_after(milliseconds(10));
    REQUIRE(scope.post([&] { ++ran; }));

    std::this_thread::sleep_for(milliseconds(100)); // not pumping
    REQUIRE(ran.load() == 0);

    // A scope made on another thread while the window lives is refused rather
    // than given a window nobody pumps.
    bool refused = false;
    bool other_is_main = true;
    std::thread other([&] {
        MainThreadScope foreign;
        refused = !foreign.post([] {});
        other_is_main = is_main_thread();
    });
    other.join();
    REQUIRE(refused);
    REQUIRE_FALSE(other_is_main);

    REQUIRE(pump_until([&] { return ran.load() == 2; }));
}

FRAMEWORK_TEST(a_registered_host_loop_is_used_and_the_fallback_stays_out_of_it) {
    CountingLoop host;
    const HostRunLoopToken token = register_host_run_loop(host);
    REQUIRE(token != 0);
    {
        MainThreadScope scope;
        int fires = 0;
        MainThreadTimer timer(scope, [&] { ++fires; });
        timer.fire_every(milliseconds(15));
        REQUIRE(host.timers_added >= 1); // the host's polling timer and the timer itself
        REQUIRE(timer.pending());
        REQUIRE_FALSE(detail::win32_fallback_live());
        REQUIRE(find_fallback_window() == nullptr);

        // Pumping drives nothing: the host owns this scope's work.
        pump_for(milliseconds(60));
        REQUIRE(fires == 0);
    }
    REQUIRE(unregister_host_run_loop(token));
    REQUIRE_FALSE(main_thread_supported());
}

FRAMEWORK_TEST(destroying_every_scope_leaves_no_window_class_or_timer_behind) {
    std::atomic<int> fires{0};
    {
        MainThreadScope first;
        MainThreadScope second;
        MainThreadTimer a(first, [&] { ++fires; });
        MainThreadTimer b(second, [&] { ++fires; });
        a.fire_every(milliseconds(10));
        b.fire_every(milliseconds(10));
        REQUIRE(find_fallback_window() != nullptr);
        REQUIRE(fallback_class_registered()); // control: the probe can see a live class
        REQUIRE(pump_until([&] { return fires.load() >= 2; }));
    }
    REQUIRE_FALSE(detail::win32_fallback_live());
    REQUIRE_FALSE(main_thread_supported());
    REQUIRE(find_fallback_window() == nullptr);
    REQUIRE_FALSE(fallback_class_registered());

    const int after_teardown = fires.load();
    pump_for(milliseconds(80));
    REQUIRE(fires.load() == after_teardown);

    // The next scope starts a fresh window.
    {
        MainThreadScope again;
        bool ran = false;
        REQUIRE(again.post([&] { ran = true; }));
        REQUIRE(pump_until([&] { return ran; }));
    }
    REQUIRE(find_fallback_window() == nullptr);
}

FRAMEWORK_TEST(a_one_shot_fires_once_and_a_cancelled_timer_never_fires) {
    MainThreadScope scope;
    int once = 0;
    int cancelled = 0;
    MainThreadTimer one(scope, [&] { ++once; });
    MainThreadTimer gone(scope, [&] { ++cancelled; });
    one.fire_after(milliseconds(10));
    gone.fire_after(milliseconds(10));
    gone.cancel();
    REQUIRE(pump_until([&] { return once == 1; }));
    pump_for(milliseconds(80));
    REQUIRE(once == 1);
    REQUIRE(cancelled == 0);
    REQUIRE_FALSE(one.pending());
}

FRAMEWORK_TEST(a_task_may_destroy_its_own_scope) {
    auto scope = std::make_unique<MainThreadScope>();
    bool ran = false;
    bool dropped_ran = false;
    MainThreadScope::Handle handle = scope->handle();
    REQUIRE(scope->post([&] {
        ran = true;
        scope.reset();
    }));
    REQUIRE(handle.post([&] { dropped_ran = true; }));
    REQUIRE(pump_until([&] { return ran; }));
    pump_for(milliseconds(30));
    REQUIRE_FALSE(dropped_ran);
    REQUIRE_FALSE(handle.alive());
    REQUIRE(find_fallback_window() == nullptr);
}

int main() { return framework_test::run_all(); }
