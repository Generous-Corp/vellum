// The device-release queue runs releases off the thread that hands them over,
// one at a time and in order, keeps its backlog bounded, and serializes
// shutdown with handoff so no release reaches the queue after its drain.
//
//   gpu-runtime-device-release-queue-test queue     ordering and backlog
//   gpu-runtime-device-release-queue-test overlap   a handoff racing shutdown

#include "detail/device_release.hpp"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

using gpu_runtime::detail::device_release_stats;
using gpu_runtime::detail::release_device_in_background;
using gpu_runtime::detail::wait_for_device_releases;
using Clock = std::chrono::steady_clock;

int failures = 0;

void check(bool condition, const char* what) {
    if (!condition) {
        std::fprintf(stderr, "FAIL: %s\n", what);
        ++failures;
    }
}

void open_gate(std::atomic<bool>& gate) {
    gate.store(true);
    gate.notify_all();
}

void wait_gate(std::atomic<bool>& gate) {
    gate.wait(false);
}

void slow_releases_do_not_block_the_caller() {
#if defined(__APPLE__)
    const auto before = device_release_stats();
    const auto caller = std::this_thread::get_id();
    std::atomic<bool> off_caller{true};
    // Each release waits (bounded) until the caller has returned from every
    // handoff. Released inline, the first one would see the flag unset.
    std::atomic<bool> handoffs_returned{false};
    std::atomic<bool> ran_before_handoffs_returned{false};
    std::mutex order_lock;
    std::vector<int> order;
    for (int i = 0; i < 4; ++i) {
        release_device_in_background([&, i] {
            if (std::this_thread::get_id() == caller) off_caller = false;
            const auto deadline = Clock::now() + std::chrono::seconds(5);
            while (!handoffs_returned.load() && Clock::now() < deadline)
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
            if (!handoffs_returned.load()) ran_before_handoffs_returned = true;
            const std::lock_guard<std::mutex> lock(order_lock);
            order.push_back(i);
        });
    }
    handoffs_returned = true;
    wait_for_device_releases();
    check(!ran_before_handoffs_returned.load(), "a handoff waited for its release to run");
    check(off_caller.load(), "a release ran on the thread that handed it over");
    check(order == std::vector<int>({0, 1, 2, 3}), "releases did not run one at a time, in order");
    const auto after = device_release_stats();
    check(after.handed_over - before.handed_over == 4, "the queue did not count four handoffs");
    check(after.completed - before.completed == 4, "not every release completed");
#endif
}

void a_burst_of_releases_keeps_a_bounded_backlog() {
#if defined(__APPLE__)
    wait_for_device_releases();
    const auto before = device_release_stats();
    const auto caller = std::this_thread::get_id();
    // The first release holds the worker until every handoff has been made,
    // so the queue is full when the overflow handoff arrives.
    std::atomic<bool> worker_may_continue{false};
    std::atomic<int> ran{0};
    std::atomic<int> ran_on_caller{0};
    const int handoffs = static_cast<int>(gpu_runtime::detail::kMaxPendingDeviceReleases) + 1;
    for (int i = 0; i < handoffs; ++i) {
        release_device_in_background([&, i] {
            if (i == 0) wait_gate(worker_may_continue);
            if (std::this_thread::get_id() == caller) ++ran_on_caller;
            ++ran;
        });
    }
    const auto at_overflow = device_release_stats();
    open_gate(worker_may_continue);
    wait_for_device_releases();
    const auto after = device_release_stats();
    check(at_overflow.handed_over - before.handed_over == gpu_runtime::detail::kMaxPendingDeviceReleases,
          "the queue did not take exactly its bound of releases");
    check(at_overflow.inline_released - before.inline_released == 1,
          "the handoff past the bound did not run on the calling thread");
    check(ran_on_caller.load() == 1, "the overflow release did not run on the calling thread");
    check(ran.load() == handoffs, "a release in the burst did not run");
    check(after.peak_pending <= gpu_runtime::detail::kMaxPendingDeviceReleases,
          "more releases waited on the queue than its bound");
    check(after.completed - before.completed == after.handed_over - before.handed_over,
          "a queued release did not complete");
#endif
}

#if defined(__APPLE__)
// Rendezvous for a handoff paused after it has seen the queue open and before
// it submits, while another thread shuts the queue down.
struct Overlap final {
    std::atomic<bool> handoff_admitted{false};
    std::atomic<bool> handoff_may_submit{false};
    std::atomic<bool> shutdown_waiting{false};
    std::atomic<bool> shutdown_returned{false};
    std::atomic<int> events{0};

    void signal(std::atomic<bool>& flag) {
        flag.store(true);
        flag.notify_all();
        events.fetch_add(1);
        events.notify_all();
    }
};

Overlap overlap;
#endif

int a_handoff_racing_shutdown_is_drained_or_inline() {
#if defined(__APPLE__)
    gpu_runtime::detail::DeviceReleaseTestHooks hooks;
    hooks.handoff_admitted = [](void*) {
        overlap.signal(overlap.handoff_admitted);
        wait_gate(overlap.handoff_may_submit);
    };
    hooks.shutdown_waiting_for_admission = [](void*) { overlap.signal(overlap.shutdown_waiting); };
    gpu_runtime::detail::set_device_release_test_hooks(hooks);

    const auto before = device_release_stats();
    std::atomic<bool> release_ran{false};
    bool ran_when_shutdown_returned = false;
    std::thread closing([&] { release_device_in_background([&] { release_ran = true; }); });
    wait_gate(overlap.handoff_admitted);
    std::thread unloading([&] {
        gpu_runtime::detail::shut_down_device_release_queue_for_test();
        ran_when_shutdown_returned = release_ran.load();
        overlap.signal(overlap.shutdown_returned);
    });
    for (;;) {
        const int seen = overlap.events.load();
        if (overlap.shutdown_waiting.load() || overlap.shutdown_returned.load()) break;
        overlap.events.wait(seen);
    }
    if (!overlap.shutdown_waiting.load()) {
        // Resuming the handoff now would submit to a queue that has been
        // drained and released.
        std::fprintf(stderr,
                     "FAIL: shutdown drained the queue while a handoff that saw it open had not submitted\n");
        std::fflush(stderr);
        _exit(1);
    }
    open_gate(overlap.handoff_may_submit);
    closing.join();
    unloading.join();
    const auto after = device_release_stats();
    check(ran_when_shutdown_returned, "shutdown returned before the release admitted ahead of it ran");
    check(after.handed_over - before.handed_over == 1, "the admitted handoff did not reach the queue");
    check(after.completed - before.completed == 1, "the admitted release did not complete");

    // After shutdown a handoff runs on the calling thread, and waiting does
    // not touch the released queue.
    const auto caller = std::this_thread::get_id();
    bool late_on_caller = false;
    release_device_in_background([&] { late_on_caller = std::this_thread::get_id() == caller; });
    check(late_on_caller, "a handoff after shutdown did not run on the calling thread");
    wait_for_device_releases();
#endif
    if (failures == 0) std::printf("PASS handoff racing shutdown\n");
    return failures == 0 ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc >= 2 && std::strcmp(argv[1], "overlap") == 0) return a_handoff_racing_shutdown_is_drained_or_inline();
    slow_releases_do_not_block_the_caller();
    a_burst_of_releases_keeps_a_bounded_backlog();
    if (failures == 0) std::printf("PASS device release queue\n");
    return failures == 0 ? 0 : 1;
}
