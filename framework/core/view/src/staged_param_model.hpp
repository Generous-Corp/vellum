#pragma once

#include <vellum/value/param_model.hpp>
#include <vellum/value/param_metadata.hpp>
#include <algorithm>
#include <cmath>
#include <memory>
#include <vector>
#include <stdexcept>

namespace vellum::view {

// Keep the proxy alive with its bridge: widgets and subscriptions borrow it.
// Acceptance switches it to forwarding without replacing those references.
class StagedParamModel : public value::ParamModel {
public:
    explicit StagedParamModel(value::ParamModel& source) : source_(source) {}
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
        n = std::clamp(n, 0.0, 1.0);
        const auto count = value_count(p);
        if (count > 1)
            n = value::value_index_to_normalized(value::normalized_to_value_index(n, count), count);
        const bool changed = normalized(p) != n;
        edits_.push_back({Kind::write, p, n});
        if (!changed) return;
        const auto listeners = listeners_;
        for (const auto& listener : listeners)
            if (listener->callback) listener->callback(p, n);
    }
    void begin(value::ParamHandle p) override {
        if (staging_) edits_.push_back({Kind::begin, p, 0}); else source_.begin(p);
    }
    void end(value::ParamHandle p) override {
        if (staging_) edits_.push_back({Kind::end, p, 0}); else source_.end(p);
    }
    std::string display_text(value::ParamHandle p, double n) override { return source_.display_text(p, n); }
    int value_count(value::ParamHandle p) override { return source_.value_count(p); }
    value::Subscription subscribe(Listener callback) override {
        auto listener = std::make_shared<Registration>();
        listener->callback = std::move(callback);
        // Register while rollback is possible; subscribe itself may throw.
        listener->source = source_.subscribe([this, weak = std::weak_ptr(listener)](auto p, double n) {
            if (auto entry = weak.lock(); !staging_ && !replaying_ && entry && entry->callback)
                entry->callback(p, n);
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
    bool accept() noexcept {
        staging_ = false;
        replaying_ = true;
        auto edits = std::move(edits_);
        bool ok = true;
        for (const auto& edit : edits) {
            try {
                if (edit.kind == Kind::write) source_.set_normalized(edit.param, edit.value);
                else if (edit.kind == Kind::begin) source_.begin(edit.param);
                else source_.end(edit.param);
            } catch (...) { ok = false; }
        }
        replaying_ = false;
        return ok;
    }
private:
    enum class Kind { write, begin, end };
    struct Edit { Kind kind; value::ParamHandle param; double value; };
    struct Registration { Listener callback; value::Subscription source; };
    value::ParamModel& source_;
    std::string error_;
    bool staging_ = true;
    bool replaying_ = false;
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
