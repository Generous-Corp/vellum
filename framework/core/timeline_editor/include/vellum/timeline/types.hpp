#pragma once

#include <compare>
#include <cstdint>

namespace vellum::timeline {

struct ItemId {
    std::uint64_t value = 0;
    constexpr bool valid() const noexcept { return value != 0; }
    constexpr auto operator<=>(const ItemId&) const = default;
};

struct TickPosition {
    std::int64_t value = 0;
    constexpr auto operator<=>(const TickPosition&) const = default;
};

struct TickDuration {
    std::int64_t value = 0;
    constexpr auto operator<=>(const TickDuration&) const = default;
};

constexpr TickPosition operator+(TickPosition position, TickDuration duration) noexcept {
    return {position.value + duration.value};
}

} // namespace vellum::timeline
