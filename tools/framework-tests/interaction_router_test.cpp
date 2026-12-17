// The interaction tracker and router: event batches, epoch restarts, source
// timeout cancellation, bounded-queue overflow and the cancel hand-off between
// the producer and its two consumers.

#include "catch_shim.hpp"

#include <vellum/runtime/interaction_event.hpp>
#include <vellum/runtime/interaction_router.hpp>

#include <atomic>
#include <cstdint>
#include <limits>
#include <thread>
#include <type_traits>
#include <utility>
#include <vector>

using namespace vellum::runtime;

// Wire values of InteractionPhase are persisted by replay and provider payloads: appending members only.
static_assert(static_cast<std::uint8_t>(InteractionPhase::press) == 0);
static_assert(static_cast<std::uint8_t>(InteractionPhase::hold) == 1);
static_assert(static_cast<std::uint8_t>(InteractionPhase::move) == 2);
static_assert(static_cast<std::uint8_t>(InteractionPhase::release) == 3);
static_assert(static_cast<std::uint8_t>(InteractionPhase::cancel) == 4);

TEST_CASE("interaction batches preserve identity and bounded capacity",
          "[runtime][interaction-event]") {
    InteractionBatch<2> batch;
    REQUIRE(batch.append({.source_id = 4,
                          .epoch = 2,
                          .sequence = 10,
                          .provider_time_ns = 100,
                          .object_id = 7,
                          .phase = InteractionPhase::press,
                          .x = .25f,
                          .y = .5f,
                          .confidence = .9f}));
    REQUIRE(batch.append({.source_id = 4,
                          .epoch = 2,
                          .sequence = 11,
                          .provider_time_ns = 110,
                          .object_id = 7,
                          .phase = InteractionPhase::release,
                          .x = .3f,
                          .y = .5f,
                          .confidence = .9f}));
    CHECK(batch.count == 2);
    REQUIRE(batch.events_view().size() == 2);
    CHECK(batch.events[0].object_id == batch.events[1].object_id);
    CHECK_FALSE(batch.append({.source_id = 4,
                              .epoch = 2,
                              .sequence = 12,
                              .provider_time_ns = 120,
                              .object_id = 9,
                              .phase = InteractionPhase::press}));

    // Malformed state (count already past capacity) must be rejected, not written past the array.
    InteractionBatch<2> malformed;
    malformed.count = static_cast<std::uint8_t>(malformed.events.size() + 1);
    CHECK_FALSE(malformed.append({}));
}

TEST_CASE("interaction event queue preserves ordered terminal events",
          "[runtime][interaction-event]") {
    InteractionEventQueue<2> queue;
    const auto press = InteractionEvent{.source_id = 9,
                                        .epoch = 1,
                                        .sequence = 1,
                                        .object_id = 3,
                                        .phase = InteractionPhase::press,
                                        .x = .2f,
                                        .y = .4f,
                                        .confidence = .95f};
    auto release = press;
    release.sequence = 2;
    release.phase = InteractionPhase::release;
    REQUIRE(queue.try_push(press));
    REQUIRE(queue.try_push(release));
    CHECK_FALSE(queue.try_push(press));
    CHECK(queue.overflow_count() == 1);

    InteractionEvent observed;
    REQUIRE(queue.try_pop(observed));
    CHECK(observed.phase == InteractionPhase::press);
    REQUIRE(queue.try_pop(observed));
    CHECK(observed.phase == InteractionPhase::release);
    CHECK(queue.empty());
}

TEST_CASE("interaction tracker cancels held objects on restart and timeout",
          "[runtime][interaction-event]") {
    InteractionTracker<2> tracker;
    InteractionBatch<3> result;
    const auto press = InteractionEvent{.source_id = 4,
                                        .epoch = 1,
                                        .sequence = 1,
                                        .provider_time_ns = 100,
                                        .object_id = 7,
                                        .phase = InteractionPhase::press,
                                        .x = .25f,
                                        .y = .5f,
                                        .confidence = .9f};
    REQUIRE(tracker.submit(press, result) == InteractionVerdict::accepted);
    REQUIRE(tracker.active_count() == 1);

    auto restarted = press;
    restarted.epoch = 2;
    restarted.provider_time_ns = 200;
    restarted.object_id = 8;
    REQUIRE(tracker.submit(restarted, result) == InteractionVerdict::accepted);
    REQUIRE(result.events_view().size() == 2);
    CHECK(result.events_view()[0].phase == InteractionPhase::cancel);
    CHECK(result.events_view()[0].object_id == 7);
    CHECK(result.events_view()[1].phase == InteractionPhase::press);
    CHECK(tracker.active_count() == 1);

    const auto timeout = tracker.advance(128, 128);
    REQUIRE(timeout.events_view().size() == 1);
    CHECK(timeout.events_view()[0].phase == InteractionPhase::cancel);
    CHECK(timeout.events_view()[0].object_id == 8);
    CHECK(tracker.active_count() == 0);
}

TEST_CASE("full interaction tracker delivers the press that starts a new epoch",
          "[runtime][interaction-event][interaction-router]") {
    constexpr std::size_t kObjects = 64;
    auto press = InteractionEvent{.source_id = 4,
                                  .epoch = 1,
                                  .sequence = 0,
                                  .phase = InteractionPhase::press,
                                  .x = .5f,
                                  .y = .5f,
                                  .confidence = 1.0f};

    InteractionTracker<kObjects> tracker;
    InteractionTracker<kObjects>::Result result;
    for (std::uint32_t id = 0; id < kObjects; ++id) {
        press.sequence = id + 1;
        press.object_id = id;
        REQUIRE(tracker.submit(press, result) == InteractionVerdict::accepted);
    }
    REQUIRE(tracker.active_count() == kObjects);

    auto restart = press;
    restart.epoch = 2;
    restart.sequence = 1;
    restart.object_id = 1000;
    REQUIRE(tracker.submit(restart, result) == InteractionVerdict::accepted);
    const auto events = result.events_view();
    REQUIRE(events.size() == kObjects + 1);
    for (std::size_t i = 0; i < kObjects; ++i)
        CHECK(events[i].phase == InteractionPhase::cancel);
    CHECK(events.back().phase == InteractionPhase::press);
    CHECK(events.back().object_id == 1000);
    CHECK(tracker.active_count() == 1);

    // The default router size has the same bound; the press must reach both consumers.
    InteractionRouter<256> router;
    for (std::uint32_t id = 0; id < kObjects; ++id) {
        press.sequence = id + 1;
        press.object_id = id;
        REQUIRE(router.publish(press));
    }
    REQUIRE(router.publish(restart));
    InteractionEvent observed{};
    for (int consumer = 0; consumer < 2; ++consumer) {
        std::size_t presses = 0, cancels = 0;
        bool saw_restart = false;
        while (consumer == 0 ? router.try_pop_ui(observed) : router.try_pop_audio(observed)) {
            if (observed.phase == InteractionPhase::press) {
                ++presses;
                saw_restart = saw_restart || observed.object_id == 1000;
            } else if (observed.phase == InteractionPhase::cancel) {
                ++cancels;
            }
        }
        CHECK(presses == kObjects + 1);
        CHECK(cancels == kObjects);
        CHECK(saw_restart);
    }
}

TEST_CASE("interaction tracker cancels every object on a restart terminal event",
          "[runtime][interaction-event]") {
    InteractionTracker<2> tracker;
    InteractionBatch<3> result;
    const auto press = [](std::uint32_t object_id, std::uint64_t sequence) {
        return InteractionEvent{.source_id = 8,
                                .epoch = 1,
                                .sequence = sequence,
                                .object_id = object_id,
                                .phase = InteractionPhase::press,
                                .x = .2f,
                                .y = .4f,
                                .confidence = .9f};
    };
    REQUIRE(tracker.submit(press(1, 1), result) == InteractionVerdict::accepted);
    REQUIRE(tracker.submit(press(2, 2), result) == InteractionVerdict::accepted);
    auto restart_release = press(1, 3);
    restart_release.epoch = 2;
    restart_release.phase = InteractionPhase::release;
    REQUIRE(tracker.submit(restart_release, result) == InteractionVerdict::accepted);
    REQUIRE(result.events_view().size() == 2);
    CHECK(result.events_view()[0].phase == InteractionPhase::cancel);
    CHECK(result.events_view()[0].object_id == 1);
    CHECK(result.events_view()[1].phase == InteractionPhase::cancel);
    CHECK(result.events_view()[1].object_id == 2);
    CHECK(tracker.active_count() == 0);
}

TEST_CASE("interaction tracker expires each object independently and rejects stale epochs",
          "[runtime][interaction-event]") {
    InteractionTracker<2> tracker;
    InteractionBatch<3> result;
    const auto press_a = InteractionEvent{.source_id = 4,
                                          .epoch = 2,
                                          .sequence = 1,
                                          .provider_time_ns = 100,
                                          .object_id = 1,
                                          .phase = InteractionPhase::press,
                                          .x = .2f,
                                          .y = .4f,
                                          .strength = .8f,
                                          .confidence = .9f};
    auto press_b = press_a;
    press_b.sequence = 2;
    press_b.provider_time_ns = 110;
    press_b.object_id = 2;
    REQUIRE(tracker.submit(press_a, result) == InteractionVerdict::accepted);
    REQUIRE(tracker.submit(press_b, result) == InteractionVerdict::accepted);

    auto hold_b = press_b;
    hold_b.sequence = 3;
    hold_b.provider_time_ns = 120;
    hold_b.phase = InteractionPhase::hold;
    tracker.submit(hold_b, result);
    tracker.advance(5, 10);
    hold_b.sequence = 4;
    hold_b.provider_time_ns = 130;
    tracker.submit(hold_b, result);
    const auto first_expiry = tracker.advance(5, 10);
    REQUIRE(first_expiry.events_view().size() == 1);
    CHECK(first_expiry.events_view()[0].object_id == 1);
    CHECK(tracker.active_count() == 1);

    auto stale = hold_b;
    stale.epoch = 1;
    stale.sequence = 99;
    CHECK(tracker.submit(stale, result) == InteractionVerdict::rejected_order);
    CHECK(tracker.active_count() == 1);
}

TEST_CASE("interaction tracker clears an invalid terminating event and resets source",
          "[runtime][interaction-event]") {
    InteractionTracker<1> tracker;
    InteractionBatch<2> result;
    const auto press = InteractionEvent{.source_id = 4,
                                        .epoch = 1,
                                        .sequence = 1,
                                        .object_id = 3,
                                        .phase = InteractionPhase::press,
                                        .x = .2f,
                                        .y = .4f,
                                        .strength = .8f,
                                        .confidence = .9f};
    REQUIRE(tracker.submit(press, result) == InteractionVerdict::accepted);
    auto release = press;
    release.sequence = 2;
    release.phase = InteractionPhase::release;
    release.x = 2.0f;
    release.y = std::numeric_limits<float>::quiet_NaN();
    release.strength = 2.0f;
    REQUIRE(tracker.submit(release, result) == InteractionVerdict::accepted);
    CHECK(tracker.active_count() == 0);
    CHECK(result.events_view()[0].phase == InteractionPhase::release);
    CHECK(result.events_view()[0].x == .2f);
    CHECK(tracker.reset().count == 0);
}

TEST_CASE("interaction router orders events and cancels on epoch change",
          "[runtime][interaction-router]") {
    InteractionRouter<8, 8> router;
    REQUIRE(router.publish({.source_id = 1,
                            .epoch = 1,
                            .sequence = 1,
                            .object_id = 9,
                            .phase = InteractionPhase::press}));
    REQUIRE(router.publish({.source_id = 1,
                            .epoch = 1,
                            .sequence = 2,
                            .object_id = 9,
                            .phase = InteractionPhase::move}));
    REQUIRE(router.publish({.source_id = 1,
                            .epoch = 2,
                            .sequence = 1,
                            .object_id = 10,
                            .phase = InteractionPhase::press}));
    InteractionEvent event{};
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::move);
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::cancel);
    CHECK(event.object_id == 9);
}

namespace {
std::uint64_t interaction_test_clock = 0;
std::uint64_t interaction_clock() noexcept {
    return interaction_test_clock;
}
} // namespace

TEST_CASE("interaction router cancels live objects after source timeout",
          "[runtime][interaction-router]") {
    interaction_test_clock = 100;
    InteractionRouter<8, 4> router(50, interaction_clock);
    REQUIRE(router.publish({.source_id = 2,
                            .epoch = 1,
                            .sequence = 1,
                            .object_id = 3,
                            .phase = InteractionPhase::press}));
    interaction_test_clock = 151;
    REQUIRE(router.check_timeout());
    InteractionEvent event{};
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::cancel);
    CHECK(event.object_id == 3);
    CHECK_FALSE(router.check_timeout());
}

TEST_CASE("interaction router synthesizes cancellation after queue overflow",
          "[runtime][interaction-router]") {
    InteractionRouter<1, 4> router;
    REQUIRE(router.publish({.source_id = 3,
                            .epoch = 1,
                            .sequence = 1,
                            .object_id = 4,
                            .phase = InteractionPhase::press}));
    CHECK_FALSE(router.publish({.source_id = 3,
                                .epoch = 1,
                                .sequence = 2,
                                .object_id = 5,
                                .phase = InteractionPhase::press}));
    InteractionEvent event{};
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::cancel);
    CHECK(event.object_id == 4);
}

TEST_CASE("interaction router keeps one pending cancel per overflowed consumer",
          "[runtime][interaction-router]") {
    InteractionRouter<1, 4> router;
    REQUIRE(router.publish({.source_id = 8,
                            .epoch = 1,
                            .sequence = 1,
                            .object_id = 12,
                            .phase = InteractionPhase::press}));
    CHECK_FALSE(router.publish({.source_id = 8,
                                .epoch = 1,
                                .sequence = 2,
                                .object_id = 12,
                                .phase = InteractionPhase::move}));
    InteractionEvent event{};
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::cancel);
    CHECK(event.object_id == 12);
    CHECK_FALSE(router.try_pop_ui(event));
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::cancel);
    CHECK(event.object_id == 12);
    CHECK_FALSE(router.try_pop_audio(event));
}

TEST_CASE("interaction router keeps a pending cancel for every object the consumer saw",
          "[runtime][interaction-router]") {
    InteractionRouter<1, 8> router;
    REQUIRE(router.publish({.source_id = 9,
                            .epoch = 1,
                            .sequence = 1,
                            .object_id = 21,
                            .phase = InteractionPhase::press}));
    CHECK_FALSE(router.publish({.source_id = 9,
                                .epoch = 1,
                                .sequence = 2,
                                .object_id = 22,
                                .phase = InteractionPhase::press}));
    // Object 23 starts after the cancels above, so it is ordered behind them.
    CHECK(router.publish({.source_id = 9,
                          .epoch = 1,
                          .sequence = 3,
                          .object_id = 23,
                          .phase = InteractionPhase::press}));
    CHECK(router.pending_cancel_dropped_count() == 0);
    for (const bool ui : {true, false}) {
        InteractionEvent event{};
        std::vector<std::pair<InteractionPhase, std::uint32_t>> seen;
        while (ui ? router.try_pop_ui(event) : router.try_pop_audio(event))
            seen.emplace_back(event.phase, event.object_id);
        // The first press, its cancel, then the press that followed. Object 22 never
        // reached the consumer, so there is nothing to cancel for it.
        REQUIRE(seen.size() == 3);
        CHECK((seen[0] == std::pair{InteractionPhase::press, 21u}));
        CHECK((seen[1] == std::pair{InteractionPhase::cancel, 21u}));
        CHECK((seen[2] == std::pair{InteractionPhase::press, 23u}));
    }
}

TEST_CASE("interaction router keeps a release its full queue could not take",
          "[runtime][interaction-router]") {
    InteractionRouter<1, 4> router;
    REQUIRE(router.publish({.source_id = 9,
                            .epoch = 1,
                            .sequence = 1,
                            .object_id = 7,
                            .phase = InteractionPhase::press}));
    // The queue is full, so the release has no room; the tracker still ends the object.
    CHECK(router.publish({.source_id = 9,
                          .epoch = 1,
                          .sequence = 2,
                          .object_id = 7,
                          .phase = InteractionPhase::release}));
    InteractionEvent event{};
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::release);
    CHECK(event.object_id == 7);
    CHECK_FALSE(router.try_pop_ui(event));
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::release);
    CHECK_FALSE(router.try_pop_audio(event));
    CHECK(router.pending_cancel_dropped_count() == 0);
}

TEST_CASE("interaction router delivers a pending cancel before a later press on the same object",
          "[runtime][interaction-router]") {
    InteractionRouter<1, 4> router;
    REQUIRE(router.publish({.source_id = 10,
                            .epoch = 1,
                            .sequence = 1,
                            .object_id = 9,
                            .phase = InteractionPhase::press}));
    // A move that does not fit cancels object 9 and leaves the cancel pending.
    CHECK_FALSE(router.publish({.source_id = 10,
                                .epoch = 1,
                                .sequence = 2,
                                .object_id = 9,
                                .phase = InteractionPhase::move}));
    InteractionEvent event{};
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::press);
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::press);

    // The queues have room again, but the pending cancel is older than this press.
    REQUIRE(router.publish({.source_id = 10,
                            .epoch = 2,
                            .sequence = 1,
                            .object_id = 9,
                            .phase = InteractionPhase::press}));
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::cancel);
    CHECK(event.object_id == 9);
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::press);
    CHECK_FALSE(router.try_pop_ui(event));
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::cancel);
    REQUIRE(router.try_pop_audio(event));
    CHECK(event.phase == InteractionPhase::press);
    CHECK_FALSE(router.try_pop_audio(event));
}

TEST_CASE("interaction router rejects an invalid phase and ignores a zero clock",
          "[runtime][interaction-router]") {
    interaction_test_clock = 0;
    InteractionRouter<8, 4> router(50, interaction_clock);
    CHECK_FALSE(router.publish({.source_id = 10,
                                .epoch = 1,
                                .sequence = 1,
                                .object_id = 1,
                                .phase = InteractionPhase::invalid}));
    InteractionEvent event{};
    CHECK_FALSE(router.try_pop_ui(event));
    REQUIRE(router.publish({.source_id = 10,
                            .epoch = 1,
                            .sequence = 2,
                            .object_id = 1,
                            .phase = InteractionPhase::press}));
    // No usable clock reading: the timeout never fires and nothing is cancelled.
    CHECK_FALSE(router.check_timeout());
    CHECK_FALSE(router.check_timeout(1000));
    REQUIRE(router.try_pop_ui(event));
    CHECK(event.phase == InteractionPhase::press);
    CHECK_FALSE(router.try_pop_ui(event));
}

// Producer overflows tiny queues while two consumers drain concurrently. Under
// TSan this fails if the pending-cancel slots are plain (non-atomic) storage.
TEST_CASE("interaction router hands overflow cancels across threads",
          "[runtime][interaction-router][concurrency]") {
    InteractionRouter<2, 16> router;
    std::atomic<bool> done{false};
    std::atomic<int> bad_ui{0};
    std::atomic<int> bad_audio{0};
    auto consume = [&](bool ui, std::atomic<int>& bad) {
        InteractionEvent event{};
        auto pop = [&] { return ui ? router.try_pop_ui(event) : router.try_pop_audio(event); };
        for (;;) {
            const bool finished = done.load(std::memory_order_acquire);
            while (pop()) {
                if (event.phase == InteractionPhase::invalid || event.object_id < 1 ||
                    event.object_id > 16)
                    bad.fetch_add(1);
            }
            if (finished)
                break;
        }
    };
    std::thread ui_thread(consume, true, std::ref(bad_ui));
    std::thread audio_thread(consume, false, std::ref(bad_audio));
    std::uint64_t seq = 0;
    for (std::uint32_t epoch = 1; epoch <= 400; ++epoch) {
        seq = 0;
        for (std::uint32_t id = 1; id <= 16; ++id)
            (void)router.publish({.source_id = 11,
                                  .epoch = epoch,
                                  .sequence = ++seq,
                                  .object_id = id,
                                  .phase = InteractionPhase::press});
    }
    done.store(true, std::memory_order_release);
    ui_thread.join();
    audio_thread.join();
    CHECK(bad_ui.load() == 0);
    CHECK(bad_audio.load() == 0);
    CHECK(router.pending_cancel_dropped_count() == 0);
}

TEST_CASE("interaction tracker keeps active objects when a future-epoch event is malformed",
          "[runtime][interaction-event]") {
    InteractionTracker<2> tracker;
    InteractionBatch<3> result;
    const auto press = InteractionEvent{.source_id = 4,
                                        .epoch = 1,
                                        .sequence = 1,
                                        .provider_time_ns = 100,
                                        .object_id = 7,
                                        .phase = InteractionPhase::press,
                                        .x = .25f,
                                        .y = .5f,
                                        .strength = .75f,
                                        .confidence = .9f};
    REQUIRE(tracker.submit(press, result) == InteractionVerdict::accepted);

    auto bad = press;
    bad.epoch = 2;
    bad.object_id = 8;
    bad.x = 2.0f;
    CHECK(tracker.submit(bad, result) == InteractionVerdict::rejected_malformed);
    CHECK(result.events_view().empty());
    CHECK(tracker.active_count() == 1);

    // A valid restart still cancels, and the cancel keeps the contact strength.
    auto restarted = press;
    restarted.epoch = 2;
    restarted.object_id = 8;
    restarted.strength = 0.0f;
    REQUIRE(tracker.submit(restarted, result) == InteractionVerdict::accepted);
    REQUIRE(result.events_view().size() == 2);
    CHECK(result.events_view()[0].phase == InteractionPhase::cancel);
    CHECK(result.events_view()[0].strength == .75f);
}

int main() { return framework_test::run_all(); }
