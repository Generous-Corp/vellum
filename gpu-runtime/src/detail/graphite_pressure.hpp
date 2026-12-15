#pragma once

#include "include/core/SkMilestone.h"

#if SK_MILESTONE >= 160

#include "graphite_pressure_policy.hpp"
#include "include/gpu/graphite/Context.h"
#include "include/gpu/graphite/Recorder.h"

namespace vellum::detail {

// Defined by the provider, so editor and scene contexts use the same pool.
GraphiteBudgetPool& graphite_budget_pool() noexcept;

struct GraphiteOomSample {
    std::uint64_t instance_id;
    std::size_t budget;
    std::size_t resource_bytes;
};

class GraphitePressure {
public:
    GraphitePressure() = default;
    GraphitePressure(const GraphitePressure&) = delete;
    GraphitePressure& operator=(const GraphitePressure&) = delete;
    ~GraphitePressure() {
        if (reserved_) graphite_budget_pool().release();
    }

    // Cache limits are set by the thread that owns each Graphite renderer.
    // A reservation keeps the same limit while that renderer is idle.
    void reserve_budget() {
        auto& pool = graphite_budget_pool();
        if (id_ == 0) id_ = pool.next_id();
        if (!reserved_) reserved_ = pool.try_reserve();
    }

    std::size_t context_budget() const { return budget() / 2; }
    std::size_t recorder_budget() const { return budget() - context_budget(); }

    void apply_budget(skgpu::graphite::Context& context, skgpu::graphite::Recorder& recorder) {
        reserve_budget();
        const auto context_share = context_budget();
        const auto recorder_share = recorder_budget();
        if (context.maxBudgetedBytes() != context_share) context.setMaxBudgetedBytes(context_share);
        if (recorder.maxBudgetedBytes() != recorder_share) recorder.setMaxBudgetedBytes(recorder_share);
    }

    template<class Report>
    GraphiteAction poll(skgpu::graphite::Context& context,
                                skgpu::graphite::Recorder* recorder, bool dawn_oom,
                                bool dawn_lost, Report report) {
        // Consume Skia's edge even if Dawn also signalled pressure.
        const bool skia_oom = context.oomed();
        GraphiteAction action;
        if (skia_oom || dawn_oom) {
            const auto budget = context.maxBudgetedBytes() +
                (recorder ? recorder->maxBudgetedBytes() : 0);
            const auto bytes = context.currentBudgetedBytes() +
                (recorder ? recorder->currentBudgetedBytes() : 0);
            action = policy.observe(GraphiteEvent::out_of_memory);
            report(GraphiteOomSample{id_, budget, bytes});
        }
        if (dawn_lost || context.isDeviceLost()) {
            action.rebuild = policy.observe(GraphiteEvent::device_lost).rebuild;
            action.retry = true;
        }
        return action;
    }

    void purge(skgpu::graphite::Context& context, skgpu::graphite::Recorder& recorder) {
        apply_budget(context, recorder);
        recorder.freeGpuResources();
        context.freeGpuResources();
    }

    GraphitePressurePolicy policy;

private:
    std::size_t budget() const {
        return reserved_ ? policy.budget(GraphiteBudgetPool::renderer_budget) : 0;
    }

    std::uint64_t id_ = 0;
    bool reserved_ = false;
};

} // namespace vellum::detail

#endif
