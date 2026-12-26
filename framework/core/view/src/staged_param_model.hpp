#pragma once

#include <vellum/value/param_model.hpp>
#include <vellum/value/param_metadata.hpp>
#include <algorithm>
#include <cmath>
#include <memory>
#include <vector>
#include <stdexcept>
#include <utility>

namespace vellum::view {

// Keep the proxy alive with its bridge: widgets and subscriptions borrow it.
// Acceptance switches it to forwarding without replacing those references.
class StagedParamModel : public value::ParamModel {
public:
    explicit StagedParamModel(value::ParamModel& source) : source_(source) {}
    ~StagedParamModel() override { *alive_ = false; }
    value::ParamModel& source() { return source_; }
    bool staging() const { return staging_; }
    const std::string& error() const { return error_; }
    bool has_edit(value::ParamHandle p) const {
        return staging_ && std::any_of(edits_.begin(), edits_.end(),
            [p](const auto& edit) { return edit.param == p && edit.kind == Kind::write; });
    }
    [[noreturn]] void reject(std::string error) {
        error_ = std::move(error);
        throw std::runtime_error(error_);
    }
    value::ParamHandle resolve(std::string_view key) override { return source_.resolve(key); }
    double normalized(value::ParamHandle p) override {
        if (staging_)
            for (auto it = edits_.rbegin(); it != edits_.rend(); ++it)
                if (it->param == p && it->kind == Kind::write) return it->value;
        return source_.normalized(p);
    }
    void set_normalized(value::ParamHandle p, double n) override {
        if (!staging_) { source_.set_normalized(p, n); return; }
        if (!p.valid() || std::isnan(n)) return;
        if (auto* preview = dynamic_cast<value::ParamWritePreview*>(&source_)) {
            n = preview->preview_normalized(p, n);
        } else {
            n = std::clamp(n, 0.0, 1.0);
            const auto count = source_.value_count(p);
            if (count > 1)
                n = value::value_index_to_normalized(value::normalized_to_value_index(n, count), count);
        }
        const bool changed = normalized(p) != n;
        edits_.push_back({Kind::write, p, n});
        if (!changed) return;
        const auto listeners = listeners_;
        for (const auto& listener : listeners)
            listener->deliver(p, n);
    }
    void begin(value::ParamHandle p) override {
        if (staging_) edits_.push_back({Kind::begin, p, 0}); else source_.begin(p);
    }
    void end(value::ParamHandle p) override {
        if (staging_) { edits_.push_back({Kind::end, p, 0}); return; }
        if (const auto found = std::find(open_.begin(), open_.end(), p); found != open_.end())
            open_.erase(found);
        source_.end(p);
    }
    std::string display_text(value::ParamHandle p, double n) override { return source_.display_text(p, n); }
    int value_count(value::ParamHandle p) override { return source_.value_count(p); }
    value::Subscription subscribe(Listener callback) override {
        auto listener = std::make_shared<Registration>();
        listener->callback = std::move(callback);
        // Register while rollback is possible; subscribe itself may throw.
        listener->source = source_.subscribe([this, alive = std::weak_ptr(alive_), weak = std::weak_ptr(listener)](auto p, double n) {
            auto life = alive.lock();
            if (!life || !*life) return;
            if (auto entry = weak.lock(); entry && entry->callback) {
                if (staging_) entry->pending.push_back(p);
                else entry->deliver(p, n);
            }
        });
        listeners_.push_back(listener);
        return value::Subscription([listener] { listener->callback = {}; listener->source.reset(); });
    }
    value::ParamInfo info(value::ParamHandle p) override { return source_.info(p); }
    double plain(value::ParamHandle p, double n) override { return source_.plain(p, n); }
    double normalized_from_plain(value::ParamHandle p, double n) override { return source_.normalized_from_plain(p, n); }
    std::optional<double> parse_text(value::ParamHandle p, std::string_view t) override { return source_.parse_text(p, t); }
    std::optional<double> modulated_normalized(value::ParamHandle p) override {
        const auto value = source_.modulated_normalized(p);
        if (value && has_edit(p))
            reject("Reload needs a pure preview of modulation after a parameter write");
        return value;
    }

    // ParamModel has no rollback protocol. Deliver accepted edits only after
    // publication; a host exception cannot turn acceptance into rejection.
    // A host may close the editor in one of these calls; cut_off() then stops
    // the rest.
    bool accept() noexcept {
        if (!staging_) return true;
        staging_ = false;
        auto edits = std::move(edits_);
        bool ok = true;
        for (auto it = edits.begin(); it != edits.end() && !cut_off_; ++it) {
            const auto& edit = *it;
            // The candidate has already observed its intermediate values.
            // Publish only its final value so delayed host notifications cannot
            // replay an obsolete candidate state into the accepted tree.
            if (edit.kind == Kind::write && std::any_of(it + 1, edits.end(),
                [&](const auto& later) { return later.kind == Kind::write && later.param == edit.param; }))
                continue;
            try {
                if (edit.kind == Kind::write) source_.set_normalized(edit.param, edit.value);
                else if (edit.kind == Kind::begin) {
                    open_.push_back(edit.param);
                    source_.begin(edit.param);
                } else end(edit.param);
            } catch (...) { ok = false; }
        }
        const auto listener_count = listeners_.size();
        for (std::size_t i = 0; i < listener_count && !cut_off_; ++i) {
            auto listener = listeners_[i];
            auto pending = std::move(listener->pending);
            for (auto p : pending) {
                if (cut_off_) break;
                try { listener->deliver(p, source_.normalized(p)); }
                catch (...) { ok = false; }
            }
        }
        open_.clear();
        return ok;
    }

    // The editor is closed: use the source no more after this. A gesture that
    // accept() opened and did not get to end is ended here.
    void cut_off() noexcept {
        cut_off_ = true;
        for (const auto& p : std::exchange(open_, {})) {
            try { source_.end(p); } catch (...) {}
        }
        for (const auto& listener : listeners_) {
            listener->callback = {};
            listener->source.reset();
        }
    }
private:
    enum class Kind { write, begin, end };
    struct Edit { Kind kind; value::ParamHandle param; double value; };
    struct Registration {
        Listener callback;
        value::Subscription source;
        std::vector<std::pair<value::ParamHandle, double>> seen;
        std::vector<value::ParamHandle> pending;
        void deliver(value::ParamHandle p, double n) {
            auto found = std::find_if(seen.begin(), seen.end(),
                [p](const auto& entry) { return entry.first == p; });
            if (found != seen.end()) {
                if (found->second == n) return;
                found->second = n;
            } else seen.emplace_back(p, n);
            auto sink = callback;
            if (sink) sink(p, n);
        }
    };
    value::ParamModel& source_;
    std::string error_;
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);
    bool staging_ = true;
    bool cut_off_ = false;
    std::vector<value::ParamHandle> open_; // gestures accept() has begun
    std::vector<Edit> edits_;
    std::vector<std::shared_ptr<Registration>> listeners_;
};

class StagedParamMetadata final : public StagedParamModel, public value::ParamMetadata {
public:
    StagedParamMetadata(value::ParamModel& source, value::ParamMetadata& metadata)
        : StagedParamModel(source), metadata_(metadata) {}
    value::ParamRange range(value::ParamHandle p) override { return metadata_.range(p); }
    std::vector<std::string> value_labels(value::ParamHandle p) override { return metadata_.value_labels(p); }
    double plain_value(value::ParamHandle p) override {
        return has_edit(p) ? plain(p, normalized(p)) : metadata_.plain_value(p);
    }
    void set_plain_value(value::ParamHandle p, double n) override {
        if (staging())
            reject("Reload needs a pure preview of ParamMetadata::set_plain_value");
        metadata_.set_plain_value(p, n);
    }
private:
    value::ParamMetadata& metadata_;
};

inline std::unique_ptr<StagedParamModel> stage_params(value::ParamModel& source) {
    if (auto* metadata = value::metadata_of(source))
        return std::make_unique<StagedParamMetadata>(source, *metadata);
    return std::make_unique<StagedParamModel>(source);
}

} // namespace vellum::view
