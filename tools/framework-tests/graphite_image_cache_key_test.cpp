#include "framework_test.hpp"
#include "graphite_image_provider.hpp"

#include <unordered_map>

namespace {

using vellum::render::detail::GraphiteImageKey;
using vellum::render::detail::GraphiteImageKeyHash;

void check_high_bit(std::uint64_t bit) {
    GraphiteImageKeyHash hash;
    std::unordered_map<GraphiteImageKey, int, GraphiteImageKeyHash> cache;
    for (bool mipmapped : {false, true}) {
        const GraphiteImageKey low{42, mipmapped};
        auto high = low;
        high.image_id |= bit;
        const auto duplicate = high;

        CHECK(low != high);
        CHECK(hash(low) != hash(high));
        CHECK(duplicate == high);
        CHECK(hash(duplicate) == hash(high));

        const int value = mipmapped ? 2 : 0;
        CHECK(cache.emplace(low, value).second);
        CHECK(cache.emplace(high, value + 1).second);
        CHECK(cache.at(low) == value);
        CHECK(cache.at(duplicate) == value + 1);
    }
    CHECK(cache.size() == 4);
}

FRAMEWORK_TEST(image_cache_key_keeps_bit_32) {
    check_high_bit(std::uint64_t{1} << 32);
}

FRAMEWORK_TEST(image_cache_key_keeps_bit_63) {
    check_high_bit(std::uint64_t{1} << 63);
}

}  // namespace

int main() { return framework_test::run_all(); }
