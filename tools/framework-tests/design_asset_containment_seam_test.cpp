// Checks the contained asset reader at exact points inside one read. This test
// compiles its own copy of the reader with VELLUM_CONTAINMENT_TEST_SEAM, which
// calls vellum_contained_read_test_seam() at named stages; the test defines that
// function and changes the tree there, deterministically, where a race would
// only sometimes land. The shipped library is built without the seam.

#include "framework_test.hpp"

#include "design_asset_containment.hpp"
#include "design_ir_helpers.hpp"

#include <cstdio>
#include <filesystem>
#include <fstream>
#include <functional>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

#include <fcntl.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/syscall.h>
#endif

using namespace vellum::view;
namespace fs = std::filesystem;

namespace {

std::function<void(std::string_view)>& seam_action() {
    static std::function<void(std::string_view)> action;
    return action;
}

} // namespace

extern "C" void vellum_contained_read_test_seam(const char* stage) {
    if (seam_action()) seam_action()(stage);
}

namespace {

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& label) {
        path = fs::temp_directory_path() /
               ("vellum-containment-seam-" + label + "-" + std::to_string(::getpid()));
        std::error_code ec;
        fs::remove_all(path, ec);
        fs::create_directories(path);
    }
    ~TempDir() {
        seam_action() = nullptr;
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void write_bytes(const fs::path& path, const std::string& bytes) {
    fs::create_directories(path.parent_path());
    std::ofstream out(path, std::ios::binary);
    out << bytes;
}

bool exchange_paths(const fs::path& a, const fs::path& b) {
#if defined(__APPLE__)
    return ::renamex_np(a.c_str(), b.c_str(), RENAME_SWAP) == 0;
#elif defined(__linux__) && defined(SYS_renameat2)
    constexpr unsigned kRenameExchange = 1u << 1;
    return ::syscall(SYS_renameat2, AT_FDCWD, a.c_str(), AT_FDCWD, b.c_str(), kRenameExchange) == 0;
#else
    (void)a, (void)b;
    return false;
#endif
}

std::string as_string(const std::vector<std::uint8_t>& bytes) {
    return std::string(bytes.begin(), bytes.end());
}

FRAMEWORK_TEST(a_directory_exchanged_just_before_it_is_opened_is_refused) {
    TempDir tmp("base");
    const auto design = tmp.path / "design";
    write_bytes(design / "sub" / "art.png", "design-bytes");
    // The outside directory has the same relative file, so reading from the
    // wrong root would return its bytes.
    write_bytes(tmp.path / "out" / "sub" / "art.png", "secret-bytes");
    int exchanged = 0;
    seam_action() = [&](std::string_view stage) {
        if (stage == "before-base-open" && exchanged == 0)
            exchanged = exchange_paths(design, tmp.path / "out") ? 1 : -1;
    };
    const auto read = read_contained_asset(design / "sub" / "art.png", design);
    seam_action() = nullptr;
    CHECK(exchanged == 1);
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());

    // Without the exchange the same read succeeds.
    exchange_paths(design, tmp.path / "out");
    const auto again = read_contained_asset(design / "sub" / "art.png", design);
    CHECK(again.status == ContainedAssetStatus::ok);
    CHECK(as_string(again.bytes) == "design-bytes");
}

FRAMEWORK_TEST(a_directory_moved_out_while_the_walk_holds_it_is_refused) {
    TempDir tmp("moved");
    const auto design = tmp.path / "design";
    write_bytes(design / "a" / "b" / "art.png", "design-bytes");
    write_bytes(tmp.path / "sb" / "art.png", "secret-bytes");
    // Once the walk holds design/a, move it out of the design and put an
    // outside directory where a/b was. The walk's next lookup goes through
    // the moved directory.
    int moved = 0;
    seam_action() = [&](std::string_view stage) {
        if (stage != "directory-opened" || moved != 0) return;
        std::error_code ec;
        fs::rename(design / "a", tmp.path / "away", ec);
        moved = !ec && exchange_paths(tmp.path / "away" / "b", tmp.path / "sb") ? 1 : -1;
    };
    const auto read = read_contained_asset(design / "a" / "b" / "art.png", design);
    seam_action() = nullptr;
    CHECK(moved == 1);
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());
}

FRAMEWORK_TEST(a_path_with_a_nul_byte_names_nothing) {
    TempDir tmp("nul");
    const auto design = tmp.path / "design";
    write_bytes(design / "art.png", "design-bytes");
    const std::string named("art.png\0junk", 12);

    const auto contained = read_contained_asset(design / named, design);
    CHECK(contained.status == ContainedAssetStatus::outside);
    CHECK(contained.bytes.empty());
    const auto loose = read_contained_asset(design / named, {});
    CHECK(loose.status == ContainedAssetStatus::missing);
    const auto nul_directory = read_contained_asset(design / "art.png",
                                                    design.string() + std::string(1, '\0'));
    CHECK(nul_directory.status == ContainedAssetStatus::outside);

    ResolvedAssetFile file;
    CHECK(read_design_named_path(named, design, {}, file) == DesignPathRead::refused);
    CHECK(file.bytes.empty());
    // The same name without the NUL reads.
    CHECK(read_design_named_path("art.png", design, {}, file) == DesignPathRead::ok);
}

} // namespace

int main() { return framework_test::run_all(); }
