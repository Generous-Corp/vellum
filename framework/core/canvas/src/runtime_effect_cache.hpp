#pragma once

#include <cstddef>
#include <string>
#include <unordered_map>
#include <utility>

namespace vellum::canvas {

// Callers synchronize access. Store every compile result against the same
// budget, including effects whose uniforms or child bindings later fail.
template <typename Effect>
class RuntimeEffectCacheStorage {
public:
    Effect find(const std::string& source) const {
        const auto it = effects_.find(source);
        return it == effects_.end() ? Effect{} : it->second;
    }

    Effect retain(const std::string& source, Effect effect) {
        if (auto existing = find(source)) return existing;
        if (source.size() > kMaxSourceBytes) return effect;
        if (effects_.size() >= kMaxEntries || source.size() > kMaxSourceBytes - source_bytes_) {
            effects_.clear();
            source_bytes_ = 0;
        }
        const auto it = effects_.emplace(source, std::move(effect)).first;
        source_bytes_ += it->first.size();
        return it->second;
    }

private:
    static constexpr std::size_t kMaxEntries = 64;
    static constexpr std::size_t kMaxSourceBytes = 2 * 1024 * 1024;
    std::size_t source_bytes_ = 0;
    std::unordered_map<std::string, Effect> effects_;
};

} // namespace vellum::canvas

#ifdef PULP_HAS_SKIA

#include "include/core/SkData.h"
#include "include/core/SkImageFilter.h"
#include "include/core/SkMilestone.h"
#include "include/core/SkM44.h"
#include "include/core/SkShader.h"
#include "include/core/SkString.h"
#include "include/effects/SkImageFilters.h"
#include "include/effects/SkRuntimeEffect.h"

#include <array>
#include <cstdio>
#include <mutex>
#include <optional>
#include <string_view>
#include <type_traits>

namespace vellum::canvas {

inline constexpr size_t kMaxRuntimeUniformBytes = 64 * 1024;

class CheckedRuntimeShader {
public:
    explicit CheckedRuntimeShader(const sk_sp<SkRuntimeEffect>& effect) : effect_(*effect) {
        if (effect->uniformSize() > kMaxRuntimeUniformBytes) {
            error_ = "Runtime shader uniform buffer exceeds 64 KiB";
            return;
        }
        auto data = SkData::MakeZeroInitialized(effect->uniformSize());
        if (!data) {
            error_ = "Could not allocate runtime shader uniform buffer";
            return;
        }
        builder_.emplace(effect, std::move(data));
    }

    template <typename T>
    void uniform(std::string_view name, const T& value) {
        if (!error_.empty()) return;
        const auto* info = effect_.findUniform(name);
        if (!info) return;
        using Type = SkRuntimeEffect::Uniform::Type;
        constexpr auto expected = [] {
            if constexpr (std::is_same_v<T, float>) return Type::kFloat;
            else if constexpr (std::is_same_v<T, SkV2>) return Type::kFloat2;
            else if constexpr (std::is_same_v<T, SkV3>) return Type::kFloat3;
            else {
                static_assert(std::is_same_v<T, SkV4>);
                return Type::kFloat4;
            }
        }();
        if (info->type != expected ||
            (info->flags & SkRuntimeEffect::Uniform::kArray_Flag) ||
            info->sizeInBytes() != sizeof(T) ||
            info->offset > effect_.uniformSize() ||
            sizeof(T) > effect_.uniformSize() - info->offset) {
            error_ = "Runtime shader uniform '" + std::string(name) + "' has the wrong type or size";
            return;
        }
        builder_->uniform(name) = value;
    }

    void float_uniform(std::string_view name, const float (&v)[4], int count) {
        if (!error_.empty()) return;
        switch (count) {
            case 1: uniform(name, v[0]); break;
            case 2: uniform(name, SkV2{v[0], v[1]}); break;
            case 3: uniform(name, SkV3{v[0], v[1], v[2]}); break;
            case 4: uniform(name, SkV4{v[0], v[1], v[2], v[3]}); break;
            default: error_ = "Runtime shader uniform '" + std::string(name) + "' must have 1 to 4 values";
        }
    }

    void shader_child(std::string_view name, const sk_sp<SkShader>& shader) {
        if (!error_.empty()) return;
        const auto* child = effect_.findChild(name);
        if (!child) return;
        if (child->type != SkRuntimeEffect::ChildType::kShader || !shader ||
            child->index < 0 || static_cast<size_t>(child->index) >= builder_->children().size()) {
            error_ = "Invalid runtime shader child '" + std::string(name) + "'";
            return;
        }
        builder_->child(name) = shader;
    }

    sk_sp<SkShader> make_shader() {
        if (!error_.empty()) return nullptr;
        const auto children = builder_->children();
        if (children.size() != effect_.children().size()) {
            error_ = "Runtime shader child count mismatch";
            return nullptr;
        }
        for (const auto& child : effect_.children()) {
            if (child.index < 0 || static_cast<size_t>(child.index) >= children.size() ||
                children[child.index].type() != child.type) {
                error_ = "Missing or incompatible runtime shader child '" + std::string(child.name) + "'";
                return nullptr;
            }
        }
        auto shader = builder_->makeShader();
        if (!shader) error_ = "Skia could not create runtime shader";
        return shader;
    }

    sk_sp<SkImageFilter> make_content_filter(float radius) {
        if (!error_.empty()) return nullptr;
        const auto* content = effect_.findChild("content");
        if (!content || content->type != SkRuntimeEffect::ChildType::kShader) {
            error_ = "Runtime image filter requires a shader child named 'content'";
            return nullptr;
        }
        if (effect_.children().size() != 1) {
            error_ = "Runtime image filter requires exactly one child";
            return nullptr;
        }
#if SK_MILESTONE >= 160
        const std::array<std::string_view, 1> names{"content"};
        const std::array<sk_sp<SkImageFilter>, 1> inputs{};
        auto filter = SkImageFilters::RuntimeShader(
            *builder_, radius, SkSpan<const std::string_view>(names.data(), names.size()),
            SkSpan<const sk_sp<SkImageFilter>>(inputs.data(), inputs.size()));
#else
        auto filter = SkImageFilters::RuntimeShader(*builder_, radius, "content", nullptr);
#endif
        if (!filter) error_ = "Skia could not create runtime image filter";
        return filter;
    }

    const std::string& error() const { return error_; }

private:
    const SkRuntimeEffect& effect_;
    std::optional<SkRuntimeEffectBuilder> builder_;
    std::string error_;
};

class RuntimeEffectCache {
public:
    static RuntimeEffectCache& instance() {
        static RuntimeEffectCache cache;
        return cache;
    }

    // Compile and cache an SkSL shader. Returns nullptr on failure.
    // The cache is synchronized. Compilation runs outside the cache lock.
    sk_sp<SkRuntimeEffect> get_or_compile(const std::string& sksl) {
        std::string error;
        auto effect = get_or_compile(sksl, error);
        if (!effect) std::fprintf(stderr, "[SkSL] %s\n", error.c_str());
        return effect;
    }

    // Return the diagnostic to the caller that compiled this exact source.
    sk_sp<SkRuntimeEffect> get_or_compile(const std::string& sksl,
                                          std::string& error_out) {
        error_out.clear();
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (auto effect = effects_.find(sksl)) return effect;
        }

        // Compile outside lock (may be slow).
        auto result = SkRuntimeEffect::MakeForShader(SkString(sksl.data(), sksl.size()));
        if (!result.effect || !result.errorText.isEmpty()) {
            error_out = result.errorText.isEmpty() ? "Skia could not compile runtime shader"
                                                   : result.errorText.c_str();
            return nullptr;
        }

        if (result.effect->uniformSize() > kMaxRuntimeUniformBytes) {
            error_out = "Runtime shader uniform buffer exceeds 64 KiB";
            return nullptr;
        }
        std::lock_guard<std::mutex> lock(mutex_);
        return effects_.retain(sksl, std::move(result.effect));
    }

private:
    RuntimeEffectCache() = default;
    RuntimeEffectCacheStorage<sk_sp<SkRuntimeEffect>> effects_;
    std::mutex mutex_;
};

} // namespace vellum::canvas

#endif // PULP_HAS_SKIA
