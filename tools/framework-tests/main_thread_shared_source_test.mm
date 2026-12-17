// Ported from Pulp test/test_platform_main_thread_shared_source.mm: MainThreadScope
// on Apple shares one run-loop source. Thousands of idle scopes add nothing to the
// main run loop, posts keep their order, a destroyed scope's pending posts never
// run, and the source goes with the last scope.
#include "framework_test.hpp"

#include <vellum/platform/main_thread.hpp>

#import <CoreFoundation/CoreFoundation.h>

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <functional>
#include <memory>
#include <string>
#include <thread>
#include <vector>

namespace {

using namespace vellum::platform;

void spin(double seconds = 0.05) {
    CFRunLoopRunInMode(kCFRunLoopDefaultMode, seconds, false);
}

// The size of the main run loop's common-mode item set, read from its own
// description: an independent reading of the real run loop, not of this layer's
// counter. Returns -1 when the description cannot be parsed.
long main_loop_common_items() {
    CFStringRef text = CFCopyDescription(CFRunLoopGetMain());
    const CFIndex capacity =
        CFStringGetMaximumSizeForEncoding(CFStringGetLength(text), kCFStringEncodingUTF8) + 1;
    std::vector<char> buffer(static_cast<std::size_t>(capacity));
    std::string description;
    if (CFStringGetCString(text, buffer.data(), capacity, kCFStringEncodingUTF8))
        description = buffer.data();
    CFRelease(text);
    const std::size_t key = description.find("common mode items = <CFBasicHash");
    if (key == std::string::npos)
        return 0; // no common-mode items at all
    const std::size_t count = description.find("count = ", key);
    if (count == std::string::npos)
        return -1;
    return std::stol(description.substr(count + 8, 12));
}

FRAMEWORK_TEST(thousands_of_scopes_install_one_run_loop_source) {
    CHECK(main_thread_supported());
    CHECK(detail::main_thread_source_count() == 0);
    const long baseline = main_loop_common_items();
    CHECK(baseline >= 0);

    std::vector<std::unique_ptr<MainThreadScope>> scopes;
    for (int i = 0; i < 5000; ++i)
        scopes.push_back(std::make_unique<MainThreadScope>());
    CHECK(detail::main_thread_source_count() == 1);
    // The run loop itself sees at most one more source, not 5000.
    CHECK(main_loop_common_items() - baseline <= 1);

    // One scope's post still runs, though every other scope is idle.
    int ran = 0;
    CHECK(scopes[4321]->post([&] { ++ran; }));
    spin();
    CHECK(ran == 1);

    // The source goes with the last scope.
    scopes.clear();
    CHECK(detail::main_thread_source_count() == 0);
    CHECK(main_loop_common_items() == baseline);
}

FRAMEWORK_TEST(posts_run_in_order_on_the_main_thread_from_any_thread) {
    MainThreadScope scope;
    MainThreadScope other;
    std::vector<int> order;
    std::vector<int> other_order;
    for (int i = 0; i < 100; ++i) {
        scope.post([&order, i] { order.push_back(i); });
        other.post([&other_order, i] { other_order.push_back(i); });
    }
    spin();
    CHECK(order.size() == 100);
    CHECK(other_order.size() == 100);
    bool ordered = order.size() == 100 && other_order.size() == 100;
    for (int i = 0; ordered && i < 100; ++i)
        ordered = order[i] == i && other_order[i] == i;
    CHECK(ordered);

    std::atomic<bool> on_main{true};
    std::atomic<int> done{0};
    std::thread worker([&] {
        for (int i = 0; i < 20; ++i)
            scope.post([&] {
                if (!is_main_thread())
                    on_main = false;
                ++done;
            });
    });
    worker.join();
    spin();
    CHECK(done == 20);
    CHECK(on_main);

    // A task that posts again runs that post on a later pass, after its own.
    std::vector<int> nested;
    scope.post([&] {
        nested.push_back(1);
        scope.post([&] { nested.push_back(3); });
        nested.push_back(2);
    });
    spin();
    CHECK(nested == std::vector<int>({1, 2, 3}));
}

FRAMEWORK_TEST(a_destroyed_scopes_pending_posts_never_run) {
    int ran = 0;
    int survivor = 0;
    MainThreadScope keep;
    {
        MainThreadScope doomed;
        for (int i = 0; i < 10; ++i)
            doomed.post([&] { ++ran; });
        keep.post([&] { ++survivor; });
    }
    spin();
    CHECK(ran == 0);
    CHECK(survivor == 1); // a scope's destruction does not take others' work

    // A task that destroys its own scope drops the rest of that scope's queue.
    auto self = std::make_unique<MainThreadScope>();
    int first = 0;
    int second = 0;
    self->post([&] {
        ++first;
        self.reset();
    });
    auto* raw = self.get();
    raw->post([&] { ++second; });
    spin();
    CHECK(first == 1);
    CHECK(second == 0);
}

FRAMEWORK_TEST(posting_races_with_destruction_safely) {
    for (int round = 0; round < 50; ++round) {
        auto scope = std::make_unique<MainThreadScope>();
        auto handle = scope->handle();
        std::atomic<bool> stop{false};
        std::atomic<int> ran{0};
        std::thread poster([&] {
            while (!stop)
                handle.post([&] { ++ran; });
        });
        spin(0.002);
        scope.reset();
        stop = true;
        poster.join();
        const int at_destroy = ran;
        spin(0.01);
        CHECK(ran == at_destroy); // nothing runs after the scope is gone
        CHECK(!handle.post([] {}));
    }
}


FRAMEWORK_TEST(a_nested_run_loop_in_one_scope_task_still_runs_another_scope_posts) {
    MainThreadScope first;
    MainThreadScope second;
    bool second_ran = false;
    bool first_finished = false;
    bool second_ran_inside_loop = false;
    first.post([&] {
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
        while (!second_ran && std::chrono::steady_clock::now() < deadline)
            CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.01, false);
        second_ran_inside_loop = second_ran;
        first_finished = true;
    });
    second.post([&] { second_ran = true; });
    spin(0.5);
    CHECK(first_finished);
    CHECK(second_ran_inside_loop);
}

FRAMEWORK_TEST(the_shared_source_gives_back_pending_storage_with_last_scope) {
    CHECK(detail::main_thread_source_count() == 0);
    {
        std::vector<std::unique_ptr<MainThreadScope>> scopes;
        for (int i = 0; i < 100; ++i) {
            scopes.push_back(std::make_unique<MainThreadScope>());
            scopes.back()->post([] {});
        }
        CHECK(detail::main_thread_pending_capacity() >= 100);
    }
    CHECK(detail::main_thread_source_count() == 0);
    CHECK(detail::main_thread_pending_capacity() == 0);
}

FRAMEWORK_TEST(a_task_that_destroys_the_last_scope_completes) {
    auto scope = std::make_unique<MainThreadScope>();
    bool completed = false;
    MainThreadScope* raw = scope.get();
    raw->post([&] {
        scope.reset();
        completed = true;
    });
    spin();
    CHECK(completed);
    CHECK(detail::main_thread_source_count() == 0);
    MainThreadScope again;
    bool ran = false;
    again.post([&] { ran = true; });
    spin();
    CHECK(ran);
}

namespace {

struct Ticker {
    int ticks = 0;
    CFRunLoopTimerRef timer = nullptr;
    Ticker() {
        CFRunLoopTimerContext context{};
        context.info = this;
        timer = CFRunLoopTimerCreate(
            kCFAllocatorDefault, CFAbsoluteTimeGetCurrent() + 0.005, 0.005, 0, 0,
            [](CFRunLoopTimerRef, void* info) { ++static_cast<Ticker*>(info)->ticks; }, &context);
        CFRunLoopAddTimer(CFRunLoopGetMain(), timer, kCFRunLoopCommonModes);
    }
    ~Ticker() {
        CFRunLoopTimerInvalidate(timer);
        CFRelease(timer);
    }
};

template <class Done> void spin_until(Done done, double limit_seconds = 3.0) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::duration<double>(limit_seconds);
    while (!done() && std::chrono::steady_clock::now() < deadline)
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.01, false);
}

} // namespace

FRAMEWORK_TEST(a_task_that_reposts_to_its_scope_yields_to_the_run_loop) {
    MainThreadScope scope;
    Ticker ticker;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    std::vector<std::uint64_t> callouts_seen;
    std::function<void()> again = [&] {
        callouts_seen.push_back(detail::main_thread_callouts());
        if (ticker.ticks < 3 && std::chrono::steady_clock::now() < deadline)
            scope.post(again);
    };
    scope.post(again);
    spin_until([&] { return ticker.ticks >= 3; });
    CHECK(ticker.ticks >= 3);
    CHECK(callouts_seen.size() > 1);
    for (std::size_t i = 1; i < callouts_seen.size(); ++i)
        CHECK(callouts_seen[i] > callouts_seen[i - 1]);
}

FRAMEWORK_TEST(two_scopes_reposting_to_each_other_yield_to_the_run_loop) {
    MainThreadScope a;
    MainThreadScope b;
    Ticker ticker;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    int a_runs = 0;
    int b_runs = 0;
    std::function<void()> ping;
    std::function<void()> pong;
    int ticks_when_stopped = -1;
    auto keep_going = [&] {
        const bool go = ticker.ticks < 3 && std::chrono::steady_clock::now() < deadline;
        if (!go && ticks_when_stopped < 0)
            ticks_when_stopped = ticker.ticks;
        return go;
    };
    ping = [&] {
        ++a_runs;
        if (keep_going())
            b.post(pong);
    };
    pong = [&] {
        ++b_runs;
        if (keep_going())
            a.post(ping);
    };
    a.post(ping);
    spin_until([&] { return ticker.ticks >= 3; });
    CHECK(ticks_when_stopped >= 3);
    CHECK(a_runs > 0);
    CHECK(b_runs > 0);
    CHECK(std::abs(a_runs - b_runs) <= 1);
}

} // namespace

int main() {
    return framework_test::run_all();
}
