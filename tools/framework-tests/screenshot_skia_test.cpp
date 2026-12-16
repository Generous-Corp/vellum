// The built-in Skia raster screenshot backend on Linux and Windows. With no host provider
// registered, render_to_png / render_to_file / render_to_rgba must produce a real frame of a
// known view, a registered provider must still win for PNG, and degenerate sizes must be
// refused rather than cast to integers. Without screenshot_skia.cpp in the view-core closure
// these entry points return nothing and every check below fails.
#include <vellum/canvas/canvas.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/screenshot_compare.hpp>
#include <vellum/view/view.hpp>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <limits>
#include <random>
#include <system_error>
#include <string>
#include <vector>

#if !defined(_WIN32)
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace {

namespace canvas = vellum::canvas;
namespace view = vellum::view;

constexpr uint32_t kSize = 32;
constexpr uint32_t kMark = 8;

// Red marker in the top-left corner only, on the backend's dark background.
class CornerMark final : public view::View {
public:
    void paint(canvas::Canvas& target) override {
        target.set_fill_color(canvas::Color::rgba8(255, 0, 0));
        target.fill_rect(0, 0, static_cast<float>(kMark), static_cast<float>(kMark));
    }
};

class Blank final : public view::View {};

int failures = 0;

void expect(bool ok, const std::string& what) {
    if (!ok) {
        std::fprintf(stderr, "FAIL: %s\n", what.c_str());
        ++failures;
    }
}

struct Pixel {
    uint8_t r, g, b, a;
};

Pixel at(const std::vector<uint8_t>& px, uint32_t w, uint32_t x, uint32_t y) {
    const uint8_t* p = &px[(static_cast<size_t>(y) * w + x) * 4];
    return {p[0], p[1], p[2], p[3]};
}

bool is_red(Pixel p) { return p.r > 200 && p.g < 60 && p.b < 60; }
bool is_background(Pixel p) { return p.r == 30 && p.g == 30 && p.b == 46 && p.a == 255; }

void check_rgba(float scale) {
    const uint32_t side = static_cast<uint32_t>(kSize * scale);
    const std::string tag = "rgba scale " + std::to_string(scale) + ": ";
    CornerMark mark;
    uint32_t w = 0, h = 0;
    const auto px = view::render_to_rgba(mark, kSize, kSize, scale, &w, &h);
    expect(w == side && h == side, tag + "reports the scaled dimensions");
    expect(px.size() == static_cast<size_t>(side) * side * 4, tag + "buffer is width*height*4");
    if (px.size() != static_cast<size_t>(side) * side * 4) return;
    const uint32_t inset = static_cast<uint32_t>(2 * scale);
    expect(is_red(at(px, side, inset, inset)), tag + "the marker is in the top-left corner");
    expect(is_background(at(px, side, side - inset - 1, side - inset - 1)),
           tag + "the opposite corner is the background");
    expect(is_background(at(px, side, inset, side - inset - 1)),
           tag + "the bottom-left corner is the background");
    expect(is_background(at(px, side, side - inset - 1, inset)),
           tag + "the top-right corner is the background");
}

void check_png() {
    CornerMark mark;
    const auto png = view::render_to_png(mark, kSize, kSize, 1.0f);
    const auto meta = view::inspect_png_metadata(png);
    expect(meta.valid && meta.width == kSize && meta.height == kSize,
           "png: a valid PNG of the requested dimensions");
    const auto stats = view::analyze_screenshot_content(png);
    expect(stats.valid && stats.width == kSize && stats.height == kSize,
           "png: the pixels decode at the requested dimensions");
    // 64 marked pixels of 1024, over one background color.
    const double expected = static_cast<double>(kMark * kMark) / (kSize * kSize);
    expect(stats.valid && stats.unique_colors == 2, "png: exactly the marker and the background");
    expect(stats.valid && std::fabs(stats.non_background_coverage - expected) < 1e-6,
           "png: the marker covers its share of the frame");

    Blank blank;
    const auto blank_stats =
        view::analyze_screenshot_content(view::render_to_png(blank, kSize, kSize, 1.0f));
    expect(blank_stats.valid && blank_stats.unique_colors == 1 &&
               blank_stats.non_background_coverage == 0.0,
           "png: a blank view is one flat color (control)");

    const auto again = view::render_to_png(mark, kSize, kSize, 1.0f);
    expect(again == png, "png: the same view encodes to the same bytes");

    const auto scaled = view::inspect_png_metadata(view::render_to_png(mark, kSize, kSize, 2.0f));
    expect(scaled.valid && scaled.width == kSize * 2 && scaled.height == kSize * 2,
           "png: scale 2 doubles the dimensions");
}

// Creates a fresh private directory and returns its path, or an empty path on failure.
// POSIX: mkdtemp creates the directory with mode 0700 in one step, so there is no window in
// which it exists with wider permissions and a pre-existing name is never reused.
// Windows: the directory is made under %LOCALAPPDATA%, which only the current user (and
// administrators) can access and which child directories inherit, with a random name;
// create_directory only returns true when this call created it.
std::filesystem::path make_private_dir() {
#if defined(_WIN32)
    std::random_device device;
    std::mt19937_64 rng((static_cast<uint64_t>(device()) << 32) ^ device());
    std::filesystem::path base;
    if (const char* local = std::getenv("LOCALAPPDATA")) base = local;
    if (base.empty() || !std::filesystem::is_directory(base)) base = std::filesystem::temp_directory_path();
    for (int attempt = 0; attempt < 100; ++attempt) {
        const auto dir = base / ("vellum-skia-screenshot-" + std::to_string(rng()));
        std::error_code ec;
        if (std::filesystem::create_directory(dir, ec) && !ec) return dir;
    }
    return {};
#else
    std::string templ = (std::filesystem::temp_directory_path() / "vellum-skia-screenshot-XXXXXX").string();
    if (!mkdtemp(templ.data())) return {};
    return templ;
#endif
}

void check_file() {
    CornerMark mark;
    const auto expected = view::render_to_png(mark, kSize, kSize, 1.0f);
    const auto dir = make_private_dir();
    expect(!dir.empty(), "file: a private temp directory was created");
    if (dir.empty()) return;
#if !defined(_WIN32)
    struct stat st {};
    expect(::stat(dir.c_str(), &st) == 0 && (st.st_mode & 07777) == 0700 && st.st_uid == ::geteuid(),
           "file: the private directory is mode 0700 and owned by the current user");
#endif
    const auto path = dir / "frame.png";
    const bool wrote = view::render_to_file(mark, kSize, kSize, path.string(), 1.0f);
    expect(wrote, "file: render_to_file reports success");
    std::vector<uint8_t> on_disk;
    {
        std::ifstream in(path, std::ios::binary);
        on_disk.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
    }
    std::error_code ignored;
    std::filesystem::remove(path, ignored);
    expect(!expected.empty() && on_disk == expected, "file: the file holds the PNG render_to_png makes");

    // The parent is a subdirectory of the private directory that is never created.
    const auto missing = dir / "no-such-dir" / "frame.png";
    expect(!view::render_to_file(mark, kSize, kSize, missing.string(), 1.0f),
           "file: an unwritable path reports failure");
    expect(!std::filesystem::exists(dir / "no-such-dir"),
           "file: a failed write does not create the missing parent");
#if defined(__linux__)
    // /dev/full accepts the open and refuses the write, which a buffered stream only reports
    // when it is closed.
    if (std::filesystem::exists("/dev/full")) {
        expect(!view::render_to_file(mark, kSize, kSize, "/dev/full", 1.0f),
               "file: a write error found when the stream closes reports failure");
    }
#endif
    std::filesystem::remove_all(dir, ignored);
}

std::vector<uint8_t> fixed_provider(view::View&, uint32_t, uint32_t, float, view::ScreenshotBackend) {
    return std::vector<uint8_t>{1, 2, 3};
}

void check_provider_precedence() {
    CornerMark mark;
    view::set_screenshot_provider(fixed_provider);
    expect(view::has_screenshot_provider(), "provider: registration is visible");
    const auto png = view::render_to_png(mark, kSize, kSize, 1.0f);
    expect(png == std::vector<uint8_t>({1, 2, 3}), "provider: a registered provider wins for PNG");
    view::clear_screenshot_provider();
    expect(!view::has_screenshot_provider(), "provider: clearing it takes effect");
    expect(view::inspect_png_metadata(view::render_to_png(mark, kSize, kSize, 1.0f)).valid,
           "provider: with it cleared the built-in backend renders again");
}

void check_degenerate_sizes() {
    CornerMark mark;
    const float nan = std::numeric_limits<float>::quiet_NaN();
    const float inf = std::numeric_limits<float>::infinity();
    uint32_t w = 7, h = 7;
    expect(view::render_to_rgba(mark, 0, kSize, 1.0f, &w, &h).empty() && w == 0 && h == 0,
           "size: zero width is refused and reports 0x0");
    expect(view::render_to_rgba(mark, kSize, kSize, 0.0f, &w, &h).empty(), "size: scale 0 is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, -1.0f, &w, &h).empty(),
           "size: a negative scale is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, nan, &w, &h).empty(), "size: NaN scale is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, inf, &w, &h).empty(),
           "size: infinite scale is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, 1.0e9f, &w, &h).empty(),
           "size: a scale past the signed 32-bit range is refused");
    expect(view::render_to_rgba(mark, kSize, kSize, 0.01f, &w, &h).empty(),
           "size: a scale that rounds a side to zero is refused");
    expect(view::render_to_png(mark, kSize, kSize, nan).empty(), "size: NaN scale gives no PNG");
    expect(view::render_to_png(mark, kSize, kSize, 1.0e9f).empty(),
           "size: an out-of-range scale gives no PNG");
}

}  // namespace

int main() {
    view::clear_screenshot_provider();
    expect(!view::has_screenshot_provider(), "no host provider is registered");
    expect(view::raw_rgba_render_available(), "the built-in backend offers raw RGBA");

    check_rgba(1.0f);
    check_rgba(2.0f);
    check_png();
    check_file();
    check_provider_precedence();
    check_degenerate_sizes();

    if (failures != 0) {
        std::fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    return 0;
}
