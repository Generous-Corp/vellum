// Repeating-timer period grid and the Apple watch_fd contract, ported from the
// timing cases of Pulp's test/test_platform_main_thread.mm: staggered repeating
// timers share main-thread wake-ups, every timer has zero tolerance, a first
// fire is one to two periods away, and the Apple backend refuses descriptor
// watches without ever calling back.

#include "framework_test.hpp"

#include <vellum/platform/main_thread.hpp>

#include <CoreFoundation/CoreFoundation.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <functional>
#include <memory>
#include <thread>
#include <vector>

namespace {

using vellum::platform::MainThreadScope;
using vellum::platform::MainThreadTimer;
using namespace std::chrono_literals;

bool pump_until(const std::function<bool()>& done, std::chrono::milliseconds limit = 2000ms) {
    const auto deadline = std::chrono::steady_clock::now() + limit;
    while (!done()) {
        if (std::chrono::steady_clock::now() > deadline)
            return false;
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.005, true);
    }
    return true;
}

void pump_for(std::chrono::milliseconds span) {
    const auto deadline = std::chrono::steady_clock::now() + span;
    while (std::chrono::steady_clock::now() < deadline)
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.005, true);
}

// How late the run loop wakes for a due one-shot timer, as the median over a
// handful of raw run-loop timers (the timers under test are not involved).
// `stall` holds the main thread after arming, standing in for a host that
// cannot service a timer when it is due.
std::chrono::milliseconds median_timer_lateness(std::chrono::milliseconds stall = 0ms) {
    constexpr int kSamples = 9;
    std::vector<std::chrono::milliseconds> late;
    for (int i = 0; i < kSamples; ++i) {
        std::atomic<std::chrono::steady_clock::rep> fired_ticks{0};
        std::atomic<std::chrono::steady_clock::rep>* const slot = &fired_ticks;
        const auto due = std::chrono::steady_clock::now() + 10ms;
        CFRunLoopTimerRef t = CFRunLoopTimerCreateWithHandler(
            kCFAllocatorDefault, CFAbsoluteTimeGetCurrent() + 0.010, 0, 0, 0, ^(CFRunLoopTimerRef) {
              slot->store(std::chrono::steady_clock::now().time_since_epoch().count());
            });
        CFRunLoopTimerSetTolerance(t, 0);
        CFRunLoopAddTimer(CFRunLoopGetMain(), t, kCFRunLoopCommonModes);
        if (stall > 0ms)
            std::this_thread::sleep_for(stall);
        const bool arrived = pump_until([&] { return fired_ticks.load() != 0; }, 500ms);
        CFRunLoopTimerInvalidate(t);
        CFRelease(t);
        // A timer that never fired is as late as the wait that gave up on it.
        const std::chrono::steady_clock::time_point fired{
            std::chrono::steady_clock::duration{fired_ticks.load()}};
        late.push_back(
            arrived
                ? std::max(0ms, std::chrono::duration_cast<std::chrono::milliseconds>(fired - due))
                : 500ms);
    }
    std::sort(late.begin(), late.end());
    return late[late.size() / 2];
}

// A host whose run loop wakes later than 15 ms when a timer is due (a
// virtualized hosted runner measures about 100 ms) cannot tell timers 25 ms
// apart, so the timing cases report that they cannot run there.
bool host_resolves_timers() {
    return median_timer_lateness() <= 15ms;
}

// Counts run-loop wake-ups from sleep over a span of the default mode.
struct WakeCounter {
    std::atomic<int> wakes{0};
    CFRunLoopObserverRef obs;
    WakeCounter() {
        CFRunLoopObserverContext ctx{};
        ctx.info = this;
        obs = CFRunLoopObserverCreate(
            kCFAllocatorDefault, kCFRunLoopAfterWaiting, true, 0,
            [](CFRunLoopObserverRef, CFRunLoopActivity, void* info) {
                ++static_cast<WakeCounter*>(info)->wakes;
            },
            &ctx);
        CFRunLoopAddObserver(CFRunLoopGetMain(), obs, kCFRunLoopCommonModes);
    }
    ~WakeCounter() {
        CFRunLoopRemoveObserver(CFRunLoopGetMain(), obs, kCFRunLoopCommonModes);
        CFRelease(obs);
    }
};

// Timers started at different moments keep different phases. Raw run-loop
// timers each wake the main thread by themselves (N per period); repeating
// timers on the period grid let nearby deadlines coalesce. The control is the
// same shape on raw run-loop timers, measured with the same observer.
FRAMEWORK_TEST(staggered_repeating_timers_share_main_thread_wake_ups) {
    if (!host_resolves_timers()) {
        framework_test::skip_case("this host wakes the run loop too late to tell timers 25 ms apart");
        return;
    }
    pump_for(20ms);
    constexpr int kTimers = 8;
    constexpr auto kSpan = 4000ms;
    constexpr auto kPeriod = 200ms;
    constexpr auto kStagger = 25ms;
    const double periods = std::chrono::duration<double>(kSpan) / kPeriod;

    int control_wakes = 0;
    {
        static std::atomic<int> raw_fires;
        raw_fires = 0;
        std::vector<CFRunLoopTimerRef> raw;
        WakeCounter counter;
        for (int i = 0; i < kTimers; ++i) {
            CFRunLoopTimerRef t = CFRunLoopTimerCreate(
                kCFAllocatorDefault, CFAbsoluteTimeGetCurrent() + 0.2 + 0.025 * i, 0.2, 0, 0,
                [](CFRunLoopTimerRef, void*) { ++raw_fires; }, nullptr);
            CFRunLoopTimerSetTolerance(t, 0);
            CFRunLoopAddTimer(CFRunLoopGetMain(), t, kCFRunLoopCommonModes);
            raw.push_back(t);
        }
        // One blocking call: a pump loop's own slices would count as wakes.
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, std::chrono::duration<double>(kSpan).count(), false);
        control_wakes = counter.wakes;
        for (auto t : raw) {
            CFRunLoopTimerInvalidate(t);
            CFRelease(t);
        }
        // The instrument sees every timer wake: about one per timer per period.
        CHECK(control_wakes >= static_cast<int>(kTimers * periods * 0.8));
    }

    MainThreadScope scope;
    std::atomic<int> fires{0};
    std::vector<std::unique_ptr<MainThreadTimer>> timers;
    for (int i = 0; i < kTimers; ++i)
        timers.push_back(std::make_unique<MainThreadTimer>(scope, [&] { ++fires; }));
    int wakes = 0;
    {
        for (auto& t : timers) {
            t->fire_every(kPeriod);
            pump_for(kStagger);
        }
        fires = 0;
        WakeCounter counter;
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, std::chrono::duration<double>(kSpan).count(), false);
        wakes = counter.wakes;
    }
    for (auto& t : timers)
        t->cancel();
    // Every timer still fires at its nominal rate.
    CHECK(fires >= static_cast<int>(kTimers * periods * 0.8));
    CHECK(fires <= static_cast<int>(kTimers * periods * 1.2) + kTimers);
    // Wake-ups are well below one per timer per period.
    CHECK(wakes < control_wakes * 0.4);
}

// The probe behind the skips must read a coarse host as coarse: with the main
// thread held for 40 ms after each timer is armed, the median lateness is well
// past the 15 ms the timing cases need, on any machine.
FRAMEWORK_TEST(the_timer_lateness_probe_reads_a_stalled_run_loop_as_coarse) {
    CHECK(median_timer_lateness(40ms) > 15ms);
}

FRAMEWORK_TEST(repeating_timers_and_one_shots_have_zero_tolerance) {
    MainThreadScope scope;
    MainThreadTimer timer(scope, [] {});
    for (auto period : {200ms, 10ms, 4ms, 1000ms}) {
        timer.fire_every(period);
        CHECK(timer.tolerance() == 0us);
    }
    timer.fire_after(5ms);
    CHECK(timer.tolerance() == 0us);
    timer.cancel();
}

// Started just after a 200 ms grid point, the first grid tick at least one
// period away is almost two periods out; started just before one it is one
// period out. Either way the first fire is never early and never later than
// two periods.
FRAMEWORK_TEST(a_repeating_timers_first_fire_is_one_to_two_periods_away) {
    if (!host_resolves_timers()) {
        framework_test::skip_case("this host wakes the run loop too late for a 60 ms scheduling bound");
        return;
    }
    MainThreadScope scope;
    std::atomic<int> fires{0};
    MainThreadTimer timer(scope, [&] { ++fires; });
    for (;;) {
        const double phase = std::fmod(CFAbsoluteTimeGetCurrent(), 0.2);
        if (phase > 0.01 && phase < 0.03)
            break;
        pump_for(2ms);
    }
    const auto start = std::chrono::steady_clock::now();
    timer.fire_every(200ms);
    while (fires == 0 && std::chrono::steady_clock::now() - start < 600ms)
        pump_for(2ms);
    const auto first = std::chrono::steady_clock::now() - start;
    timer.cancel();
    CHECK(fires >= 1);
    CHECK(first >= 195ms);
    CHECK(first <= 400ms + 60ms); // two periods + scheduling slack
}

// The Apple backend has no descriptor loop to lend: a watch is refused and the
// callback never runs, even for a descriptor that is readable.
FRAMEWORK_TEST(apple_watch_fd_is_refused_and_never_calls_back) {
    int fds[2];
    CHECK(::pipe(fds) == 0);
    MainThreadScope scope;
    std::atomic<int> calls{0};
    auto watch = scope.watch_fd(fds[0], [&] { ++calls; });
    CHECK(!watch);
    CHECK(::write(fds[1], "x", 1) == 1);
    pump_for(50ms);
    CHECK(calls == 0);
    CHECK(!scope.watch_fd(-1, [&] { ++calls; }));
    ::close(fds[0]);
    ::close(fds[1]);
}

} // namespace

int main(int argc, char** argv) {
    return framework_test::run_all(argc, argv);
}
