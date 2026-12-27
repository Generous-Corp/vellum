// A rendered frame reads back with its pixels. On a software adapter (Windows
// WARP) the frame's recording was once dropped and every frame read back empty,
// so this checks the smallest scene end to end: an opaque background and one
// rectangle.
#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>
#include "../src/skia_dawn_surface_testing.hpp"

#include <atomic>
#include <chrono>
#include <cstdint>
#include <iostream>
#include <string>
#include <vector>

using namespace vellum::graphics;

namespace {

bool expect(const std::vector<std::uint8_t>& rgba, std::uint32_t width, std::uint32_t x,
            std::uint32_t y, std::uint8_t r, std::uint8_t g, std::uint8_t b,
            const char* what) {
    const auto* p = rgba.data() + (static_cast<std::size_t>(y) * width + x) * 4U;
    if (p[0] == r && p[1] == g && p[2] == b && p[3] == 255) return true;
    std::cerr << what << ": got " << int(p[0]) << ',' << int(p[1]) << ',' << int(p[2]) << ','
              << int(p[3]) << '\n';
    return false;
}

}  // namespace

int main() {
    std::atomic_bool finished{false};
    std::size_t sleeps = 0;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
    const bool completed = vellum::graphics::testing::wait_for_readback(
        finished, deadline,
        [&] { finished.store(true, std::memory_order_release); },
        [&] { ++sleeps; });
    if (!completed || sleeps != 0) {
        std::cerr << "readback completion slept after the pump completed\n";
        return 1;
    }

    std::string error;
    if (!vellum::app_host::register_native_dawn_bootstrap(&error)) {
        std::cerr << error << '\n';
        return 1;
    }
    Scene scene{.width = 32.0F, .height = 16.0F, .background = Color::hex(0x102030)};
    scene.root.id = "root";
    scene.root.children.push_back({
        .id = "box",
        .kind = SceneNode::Kind::rectangle,
        .bounds = {0.0F, 0.0F, 16.0F, 16.0F},
        .fill = Color::hex(0xFF8000),
    });
    auto surface = SkiaDawnSurface::create({.width = 32U, .height = 16U}, &error);
    if (!surface) {
        std::cerr << error << '\n';
        return 1;
    }
    std::cerr << "adapter=" << surface->evidence().adapter << '\n';
    std::vector<std::uint8_t> rgba;
    std::uint32_t width = 0;
    std::uint32_t height = 0;
    if (!surface->render(scene, &error) || !surface->capture_rgba(rgba, width, height, &error)) {
        std::cerr << error << '\n';
        return 1;
    }
    bool ok = width == 32U && height == 16U;
    ok = expect(rgba, width, 24, 8, 0x10, 0x20, 0x30, "background") && ok;
    ok = expect(rgba, width, 8, 8, 0xFF, 0x80, 0x00, "rectangle") && ok;
    return ok ? 0 : 1;
}
