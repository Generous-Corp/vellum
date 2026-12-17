// Checks the built-in Skia raster backend on Linux and Windows with no host provider.
// Covers PNG and RGBA capture, provider precedence, and invalid dimensions.
// The file-output checks use a private POSIX fixture directory.
#include <vellum/canvas/canvas.hpp>
#include <vellum/view/screenshot.hpp>
#include <vellum/view/screenshot_compare.hpp>
#include <vellum/view/view.hpp>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <string>
#include <vector>

#if !defined(_WIN32)
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <random>
#include <system_error>
#include <errno.h>
#include <fcntl.h>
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

#if !defined(_WIN32)
// Root directory the fixtures are created under. CTest passes the test's own build-tree
// directory as argv[1]; the system temp directory is never used.
std::filesystem::path fixture_root;

// Stops the run at once: a fixture that cannot be made private must not be written to.
[[noreturn]] void fatal(const std::string& what) {
    std::fprintf(stderr, "FATAL: %s\n", what.c_str());
    std::fflush(stderr);
    std::exit(2);
}

std::string random_suffix() {
    static std::random_device device;
    static std::mt19937_64 rng((static_cast<uint64_t>(device()) << 32) ^ device());
    return std::to_string(rng());
}

// True when `st` describes a directory the OpenSSH secure_path rules accept as an ancestor:
// owned by the current user or root, and not writable by group or others unless it is
// sticky and root-owned.
bool acceptable_ancestor(const struct stat& st) {
    if (!S_ISDIR(st.st_mode)) return false;
    if (st.st_uid != ::geteuid() && st.st_uid != 0) return false;
    if ((st.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
        return (st.st_mode & S_ISVTX) != 0 && st.st_uid == 0;
    }
    return true;
}

// Audits every component of the absolute path with lstat, from "/" down to and including the
// last one: no symlinks, and every directory passes acceptable_ancestor. The last component is
// created (mode 0700) when missing and must additionally be owned by the current user and not
// writable by group or others. Any failure is fatal. Returns the lstat of the last component.
struct stat audit_path(const std::filesystem::path& absolute_path, bool create_last) {
    if (!absolute_path.is_absolute()) fatal("fixture root is not an absolute path");
    std::filesystem::path cur = absolute_path.root_path();
    std::vector<std::filesystem::path> parts;
    for (const auto& part : absolute_path.relative_path()) {
        if (part.empty() || part == ".") continue;
        if (part == "..") fatal("fixture root contains '..'");
        parts.push_back(part);
    }
    struct stat st {};
    if (::lstat(cur.c_str(), &st) != 0 || !acceptable_ancestor(st)) fatal("'/' failed the path audit");
    for (size_t i = 0; i < parts.size(); ++i) {
        cur /= parts[i];
        const bool last = i + 1 == parts.size();
        if (::lstat(cur.c_str(), &st) != 0) {
            if (errno != ENOENT || !last || !create_last) fatal("cannot lstat " + cur.string());
            if (::mkdir(cur.c_str(), 0700) != 0 && errno != EEXIST) fatal("cannot create " + cur.string());
            if (::lstat(cur.c_str(), &st) != 0) fatal("cannot lstat " + cur.string());
        }
        if (S_ISLNK(st.st_mode)) fatal("symlink in fixture path: " + cur.string());
        if (!acceptable_ancestor(st)) fatal("unsafe directory in fixture path: " + cur.string());
        if (last && (st.st_uid != ::geteuid() || (st.st_mode & (S_IWGRP | S_IWOTH)) != 0)) {
            fatal("fixture root must be owned by the current user and not writable by others");
        }
    }
    return st;
}

bool same_inode(const struct stat& a, const struct stat& b) {
    return a.st_dev == b.st_dev && a.st_ino == b.st_ino;
}

// A private child directory, held open by descriptor so a swap of the root or the child is
// detected: verify() re-checks both against the descriptors taken at creation.
struct PrivateDir {
    std::filesystem::path path;
    std::string name;
    std::filesystem::path root;
    int root_fd = -1;
    int child_fd = -1;
    struct stat root_st {};
    struct stat child_st {};

    void verify() const {
        struct stat now {};
        if (::fstat(root_fd, &now) != 0 || !same_inode(now, root_st) || now.st_uid != ::geteuid() ||
            (now.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
            fatal("fixture root changed");
        }
        struct stat by_path {};
        if (::lstat(root.c_str(), &by_path) != 0 || S_ISLNK(by_path.st_mode) || !same_inode(by_path, root_st)) {
            fatal("fixture root path no longer names the audited directory");
        }
        if (::fstat(child_fd, &now) != 0 || !same_inode(now, child_st) || now.st_uid != ::geteuid() ||
            (now.st_mode & 07777) != 0700) {
            fatal("fixture directory changed");
        }
        if (::fstatat(root_fd, name.c_str(), &by_path, AT_SYMLINK_NOFOLLOW) != 0 ||
            S_ISLNK(by_path.st_mode) || !same_inode(by_path, child_st)) {
            fatal("fixture directory entry no longer names the created directory");
        }
    }
    // Removes the child (and anything left in it), then closes the descriptors. Returns false
    // when the directory is still there.
    bool cleanup() {
        std::error_code ignored;
        std::filesystem::remove_all(path, ignored);
        const bool removed = !std::filesystem::exists(path, ignored);
        if (child_fd >= 0) ::close(child_fd);
        if (root_fd >= 0) ::close(root_fd);
        child_fd = root_fd = -1;
        return removed;
    }
};

// Audits the root path, opens it without following links, and creates the child with mkdirat
// (mode 0700, never reusing a name). Every failure is fatal.
PrivateDir make_private_dir_in(const std::filesystem::path& root) {
    PrivateDir dir;
    dir.root = root;
    const struct stat audited = audit_path(root, true);
    dir.root_fd = ::open(root.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (dir.root_fd < 0) fatal("cannot open the fixture root without following links");
    if (::fstat(dir.root_fd, &dir.root_st) != 0 || !same_inode(dir.root_st, audited)) {
        fatal("fixture root changed while it was opened");
    }
    for (int attempt = 0; attempt < 100; ++attempt) {
        dir.name = "vellum-skia-screenshot-" + random_suffix();
        if (::mkdirat(dir.root_fd, dir.name.c_str(), 0700) == 0) break;
        if (errno != EEXIST) fatal("mkdirat failed");
        dir.name.clear();
    }
    if (dir.name.empty()) fatal("could not create a fixture directory");
    dir.child_fd = ::openat(dir.root_fd, dir.name.c_str(), O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (dir.child_fd < 0 || ::fstat(dir.child_fd, &dir.child_st) != 0) fatal("cannot open the fixture directory");
    dir.path = root / dir.name;
    dir.verify();
    return dir;
}

PrivateDir make_private_dir() { return make_private_dir_in(fixture_root); }

void check_file() {
    CornerMark mark;
    const auto expected = view::render_to_png(mark, kSize, kSize, 1.0f);
    PrivateDir fixture = make_private_dir();
    const auto dir = fixture.path;
    const auto path = dir / "frame.png";
    // The product API writes by path, so the descriptor checks bracket every write: a swap of
    // the root or the directory is caught before and after the file is opened for writing.
    fixture.verify();
    const bool wrote = view::render_to_file(mark, kSize, kSize, path.string(), 1.0f);
    fixture.verify();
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
    fixture.verify();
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
    fixture.verify();
    expect(fixture.cleanup(), "file: the fixture directory was removed");
}

#endif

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

int main([[maybe_unused]] int argc, [[maybe_unused]] char** argv) {
#if !defined(_WIN32)
    if (argc != 2 || argv[1][0] == '\0') {
        std::fprintf(stderr, "usage: %s <fixture-root-directory>\n", argv[0]);
        return 2;
    }
    fixture_root = std::filesystem::absolute(argv[1]).lexically_normal();
    if (!fixture_root.has_filename()) fixture_root = fixture_root.parent_path();
#endif
    view::clear_screenshot_provider();
    expect(!view::has_screenshot_provider(), "no host provider is registered");
    expect(view::raw_rgba_render_available(), "the built-in backend offers raw RGBA");

    check_rgba(1.0f);
    check_rgba(2.0f);
    check_png();
#if !defined(_WIN32)
    check_file();
#endif
    check_provider_precedence();
    check_degenerate_sizes();

    if (failures != 0) {
        std::fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    return 0;
}
