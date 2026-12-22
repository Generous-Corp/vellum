#include "first_frame_latency_json.hpp"
#include "framework_test.hpp"

using first_frame_latency::json_string;

int main() {
    CHECK(json_string("Metal \"GPU\" \\ adapter") == R"("Metal \"GPU\" \\ adapter")");
    constexpr char hex[] = "0123456789abcdef";
    for (int code = 0; code < 0x20; ++code) {
        std::string expected = R"("\u00)";
        expected += hex[code / 16];
        expected += hex[code % 16];
        expected += '"';
        CHECK(json_string(std::string(1, static_cast<char>(code))) == expected);
    }
    return framework_test::failures_in_case() == 0 ? 0 : 1;
}
