#include "catch_shim.hpp"
#include "../../framework/core/view/platform/linux/x11_display_scale.hpp"
#include <vellum/view/host_window_scale.hpp>
#include <limits>

using namespace vellum::view;
using namespace vellum::view::detail;

TEST_CASE("Xft DPI is locale independent and rejects invalid values") {
    CHECK(xft_dpi_scale("96") == 1.0f);
    CHECK(xft_dpi_scale("120") == 1.25f);
    CHECK(xft_dpi_scale("144") == 1.5f);
    CHECK(xft_dpi_scale(" 192\n") == 2.0f);
    for (auto value : {"", "0", "-96", "nan", "inf", "1e30", "96garbage", "144,0", "23", "769"})
        CHECK(xft_dpi_scale(value) == 1.0f);
    CHECK(valid_x11_scale(16.0f));
    CHECK(valid_x11_scale(0.125f));
    CHECK(!valid_x11_scale(65536.0f));
    CHECK(xft_dpi_scale("1536") == 1.0f);
    CHECK(!valid_x11_scale(std::numeric_limits<float>::infinity()));
    CHECK(!valid_x11_scale(std::numeric_limits<float>::quiet_NaN()));
}

TEST_CASE("X11 sizes round once and retain native resize pixels") {
    for (float scale : {1.0f, 1.25f, 1.5f, 2.0f}) {
        HostWindowScale size(101, 81, scale);
        CHECK(size.native_width() == std::lround(101 * scale));
        CHECK(size.native_height() == std::lround(81 * scale));
        CHECK(size.to_logical(-10, 20).x == -10 / scale);
        size.note_native_size(203, 157);
        CHECK(size.native_width() == 203);
        CHECK(size.native_height() == 157);
        CHECK(size.exact_width() == 203 / scale);
        size.set_logical_size(x11_logical_size(UINT32_MAX, scale), x11_logical_size(0, scale));
        CHECK(size.native_width() <= 65535);
        CHECK(size.native_height() >= 1);
    }
}

int main() { return framework_test::run_all(); }
