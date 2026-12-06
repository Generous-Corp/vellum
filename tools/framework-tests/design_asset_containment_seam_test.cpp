// Checks the contained asset reader at exact points inside one read. This test
// compiles its own copy of the reader with VELLUM_CONTAINMENT_TEST_SEAM, which
// calls vellum_contained_read_test_seam() at named stages; the test defines that
// function and changes the tree there, deterministically, where a race would
// only sometimes land. The shipped library is built without the seam.

#include "framework_test.hpp"

#include "design_asset_containment.hpp"
#include "design_ir_helpers.hpp"

#include <cerrno>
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

// -1 leaves the reader's probe to decide whether the kernel confines the
// lookup; 0 makes it walk one component at a time instead.
int g_beneath = -1;

extern "C" void vellum_contained_read_test_seam(const char* stage) {
    if (seam_action()) seam_action()(stage);
}

extern "C" int vellum_contained_read_test_seam_beneath() { return g_beneath; }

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
        g_beneath = -1;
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

// The outcome of an exchange the seam attempted: 1 done, 0 not attempted,
// -1 failed with `error`.
struct Exchange {
    int done = 0;
    int error = 0;
    void attempt(const fs::path& a, const fs::path& b) {
        errno = 0;
        if (exchange_paths(a, b)) {
            done = 1;
        } else {
            done = -1;
            error = errno;
        }
    }
    // True when the exchange failed only because this platform or filesystem
    // does not offer it; the case is then skipped. Any other failure is not.
    bool unsupported() const {
        return done == -1 && (error == 0 || error == ENOTSUP || error == EOPNOTSUPP ||
                              error == EINVAL || error == ENOSYS);
    }
};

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
    Exchange exchanged;
    seam_action() = [&](std::string_view stage) {
        if (stage == "before-base-open" && exchanged.done == 0)
            exchanged.attempt(design, tmp.path / "out");
    };
    const auto read = read_contained_asset(design / "sub" / "art.png", design);
    seam_action() = nullptr;
    if (exchanged.unsupported()) {
        framework_test::skip_case("no atomic exchange here");
        return;
    }
    CHECK(exchanged.done == 1);
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());

    // Without the exchange the same read succeeds.
    exchange_paths(design, tmp.path / "out");
    const auto again = read_contained_asset(design / "sub" / "art.png", design);
    CHECK(again.status == ContainedAssetStatus::ok);
    CHECK(as_string(again.bytes) == "design-bytes");
}

// The walk that stands in where the kernel does not confine the lookup.
FRAMEWORK_TEST(a_directory_moved_out_while_the_walk_holds_it_is_refused) {
    TempDir tmp("moved");
    g_beneath = 0;
    const auto design = tmp.path / "design";
    write_bytes(design / "a" / "b" / "art.png", "design-bytes");
    write_bytes(tmp.path / "sb" / "art.png", "secret-bytes");
    // Once the walk holds design/a, move it out of the design and put an
    // outside directory where a/b was. The walk's next lookup goes through
    // the moved directory.
    bool renamed = false;
    Exchange exchanged;
    seam_action() = [&](std::string_view stage) {
        if (stage != "directory-opened" || exchanged.done != 0) return;
        std::error_code ec;
        fs::rename(design / "a", tmp.path / "away", ec);
        renamed = !ec;
        if (renamed) exchanged.attempt(tmp.path / "away" / "b", tmp.path / "sb");
    };
    const auto read = read_contained_asset(design / "a" / "b" / "art.png", design);
    seam_action() = nullptr;
    CHECK(renamed);
    if (exchanged.unsupported()) {
        framework_test::skip_case("no atomic exchange here");
        return;
    }
    CHECK(exchanged.done == 1);
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());
}

// The file was opened and checked inside the design, then the directory
// holding it is moved out of the design before the read. What was read is
// discarded and the read is refused.
FRAMEWORK_TEST(a_subtree_moved_out_between_the_check_and_the_read_is_refused) {
    TempDir tmp("checked");
    const auto design = tmp.path / "design";
    write_bytes(design / "a" / "art.png", "moved-bytes");
    bool moved = false;
    seam_action() = [&](std::string_view stage) {
        if (stage != "checked" || moved) return;
        std::error_code ec;
        fs::rename(design / "a", tmp.path / "away", ec);
        moved = !ec;
    };
    const auto read = read_contained_asset(design / "a" / "art.png", design);
    seam_action() = nullptr;
    CHECK(moved);
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());

    // Back in place, the same read succeeds.
    std::error_code ec;
    fs::rename(tmp.path / "away", design / "a", ec);
    CHECK(!ec);
    const auto again = read_contained_asset(design / "a" / "art.png", design);
    CHECK(again.status == ContainedAssetStatus::ok);
    CHECK(as_string(again.bytes) == "moved-bytes");
}

// The design directory itself is moved off its path between the check and
// the read, through a design opened earlier: refused, and nothing returned.
FRAMEWORK_TEST(the_design_directory_moved_between_the_check_and_the_read_is_refused) {
    TempDir tmp("root-moved");
    const auto design = tmp.path / "design";
    write_bytes(design / "art.png", "design-bytes");
    const auto opened = open_design_directory(design);
    bool moved = false;
    seam_action() = [&](std::string_view stage) {
        if (stage != "checked" || moved) return;
        std::error_code ec;
        fs::rename(design, tmp.path / "elsewhere", ec);
        moved = !ec;
    };
    const auto read = read_contained_asset(design / "art.png", *opened);
    seam_action() = nullptr;
    CHECK(moved);
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());
}

// Where the kernel confines the lookup, a component swapped for an outward
// symlink in the middle of the lookup is refused by the kernel itself, not
// left for the checks after the open.
FRAMEWORK_TEST(an_outward_symlink_swapped_in_before_the_lookup_is_refused_by_the_kernel) {
    const bool confined = contained_read_kernel_beneath();
    std::fprintf(stderr, "  kernel-confined lookup beneath a directory: %s\n",
                 confined ? "yes" : "no");
    if (!confined) {
        framework_test::skip_case("the kernel does not confine lookups beneath a directory here");
        return;
    }
    TempDir tmp("kernel");
    const auto design = tmp.path / "design";
    write_bytes(design / "sub" / "art.png", "design-bytes");
    write_bytes(tmp.path / "out" / "art.png", "secret-bytes");
    bool swapped = false;
    bool kernel_refused_escape = false;
    bool kernel_refused_symlink = false;
    seam_action() = [&](std::string_view stage) {
        if (stage == "kernel-refused") kernel_refused_escape = true;
        if (stage == "kernel-refused-symlink") kernel_refused_symlink = true;
        if (stage != "before-leaf-open" || swapped) return;
        std::error_code ec;
        fs::rename(design / "sub", design / ".sub-moved", ec);
        if (!ec) fs::create_directory_symlink("../out", design / "sub", ec);
        swapped = !ec;
    };
    const auto read = read_contained_asset(design / "sub" / "art.png", design);
    seam_action() = nullptr;
    CHECK(swapped);
    // The two kernel rejections are distinct: macOS (O_RESOLVE_BENEATH) refuses
    // the outward symlink as an escape, Linux (RESOLVE_NO_SYMLINKS) refuses
    // any symlink with ELOOP. Exactly the applicable one must fire.
#if defined(__APPLE__)
    CHECK(kernel_refused_escape && !kernel_refused_symlink);
#else
    CHECK(kernel_refused_symlink && !kernel_refused_escape);
#endif
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());
}

// On a case-insensitive volume the kernel's path for a descriptor can differ in
// case from the caller's spelling of the same directory. Ancestry is judged by
// filesystem identity, so a design opened and read under a different case than
// the one on disk is still read, and an asset outside it is still refused.
FRAMEWORK_TEST(a_design_spelled_in_another_case_is_still_read_beneath_itself) {
    TempDir tmp("case");
    write_bytes(tmp.path / "design" / "Sub" / "art.png", "design-bytes");
    write_bytes(tmp.path / "out" / "art.png", "secret-bytes");
    // Control: this volume must treat the two spellings as one directory,
    // otherwise the case proves nothing and the test says so.
    std::error_code ec;
    if (!fs::exists(tmp.path / "DESIGN" / "sub" / "ART.PNG", ec)) {
        framework_test::skip_case("the temporary directory is on a case-sensitive volume");
        return;
    }
    const auto opened = open_design_directory(tmp.path / "DESIGN");
    CHECK(opened != nullptr && opened->opened);
    const auto inside = read_contained_asset(tmp.path / "DESIGN" / "sub" / "ART.PNG", *opened);
    CHECK(inside.status == ContainedAssetStatus::ok);
    CHECK(inside.bytes.size() == 12);
    // A file outside is still outside, in any case.
    const auto outside = read_contained_asset(tmp.path / "OUT" / "art.png", *opened);
    CHECK(outside.status == ContainedAssetStatus::outside);
    CHECK(outside.bytes.empty());
}

// A file with two hard links, one in the design and one outside it, is read
// through the design's name. A lookup of the other name while the read is in
// flight must not change the verdict: on macOS it makes the kernel report that
// other name as the open file's path, so a check that trusted the reported path
// refused an asset that is in the design.
FRAMEWORK_TEST(a_hard_linked_file_is_read_whichever_link_the_kernel_reports) {
    for (const int beneath : {-1, 0}) {
        TempDir tmp("hard-link-" + std::to_string(beneath));
        g_beneath = beneath;
        const auto design = tmp.path / "design";
        write_bytes(tmp.path / "outside.png", "linked-bytes");
        fs::create_directories(design);
        std::error_code link_error;
        fs::create_hard_link(tmp.path / "outside.png", design / "linked.png", link_error);
        CHECK(!link_error);
        const auto opened = open_design_directory(design);
        int looked_up = 0;
        seam_action() = [&](std::string_view stage) {
            if (stage != "leaf-opened" && stage != "checked" && stage != "read") return;
            std::error_code ec;
            // Any lookup of the other link names it as the open file's path.
            // The lookup must itself succeed, or the trigger was never pulled.
            const auto other = fs::status(tmp.path / "outside.png", ec);
            if (!ec && fs::is_regular_file(other)) ++looked_up;
        };
        const auto read = read_contained_asset(design / "linked.png", *opened);
        seam_action() = nullptr;
        CHECK(looked_up == 3);
        CHECK(read.status == ContainedAssetStatus::ok);
        CHECK(as_string(read.bytes) == "linked-bytes");
        CHECK(read.link_count == 2);
    }
}

// A file removed from the design while it is read has no name there any more,
// so the lookup from the held directory after the read finds nothing: refused,
// and nothing returned.
FRAMEWORK_TEST(a_file_unlinked_from_the_design_during_the_read_is_refused) {
    TempDir tmp("unlinked");
    const auto design = tmp.path / "design";
    write_bytes(design / "art.png", "design-bytes");
    const auto opened = open_design_directory(design);
    bool removed = false;
    seam_action() = [&](std::string_view stage) {
        if (stage != "read" || removed) return;
        std::error_code ec;
        fs::remove(design / "art.png", ec);
        removed = !ec;
    };
    const auto read = read_contained_asset(design / "art.png", *opened);
    seam_action() = nullptr;
    CHECK(removed);
    CHECK(read.status == ContainedAssetStatus::outside);
    CHECK(read.bytes.empty());
}

// A name that now reaches a different file is refused even though the lookup
// itself succeeds: the file that was opened is no longer the one the design's
// name reaches. Checked at the stage after the first check and before the read
// finishes, in both lookup modes.
FRAMEWORK_TEST(a_name_replaced_by_another_file_after_the_check_is_refused) {
    for (const int beneath : {-1, 0}) {
        TempDir tmp("replaced-" + std::to_string(beneath));
        g_beneath = beneath;
        const auto design = tmp.path / "design";
        write_bytes(design / "a" / "art.png", "original-bytes");
        bool replaced = false;
        seam_action() = [&](std::string_view stage) {
            if (stage != "checked" || replaced) return;
            std::error_code ec;
            fs::rename(design / "a", tmp.path / "away", ec);
            if (ec) return;
            write_bytes(design / "a" / "art.png", "fresh-bytes");
            replaced = true;
        };
        const auto read = read_contained_asset(design / "a" / "art.png", design);
        seam_action() = nullptr;
        CHECK(replaced);
        CHECK(read.status == ContainedAssetStatus::outside);
        CHECK(read.bytes.empty());
    }
}

// The check before the read refuses on its own: a subtree moved out right after
// the file is opened never reaches the read.
FRAMEWORK_TEST(a_subtree_moved_out_right_after_the_open_is_refused_before_the_read) {
    for (const int beneath : {-1, 0}) {
        TempDir tmp("before-read-" + std::to_string(beneath));
        g_beneath = beneath;
        const auto design = tmp.path / "design";
        write_bytes(design / "a" / "art.png", "moved-bytes");
        bool moved = false;
        bool reached_read = false;
        seam_action() = [&](std::string_view stage) {
            if (stage == "read") reached_read = true;
            if (stage != "leaf-opened" || moved) return;
            std::error_code ec;
            fs::rename(design / "a", tmp.path / "away", ec);
            moved = !ec;
        };
        const auto read = read_contained_asset(design / "a" / "art.png", design);
        seam_action() = nullptr;
        CHECK(moved);
        CHECK(!reached_read);
        CHECK(read.status == ContainedAssetStatus::outside);
        CHECK(read.bytes.empty());
    }
}


// Walking one component at a time, a directory on the way is held by its
// descriptor. Moved out of the design right after it is opened, it still leads
// on, to a file outside; a hard link to that file placed at the same name in
// the design would let the later lookups reach the same inode. The directory
// the leaf was opened from must itself still lie beneath the design: refused,
// and nothing returned.
FRAMEWORK_TEST(a_directory_moved_out_mid_walk_is_refused_even_if_its_name_reaches_the_same_file) {
    TempDir tmp("walk-moved");
    g_beneath = 0;
    const auto design = tmp.path / "design";
    write_bytes(design / "a" / "art.png", "design-bytes");
    bool moved = false;
    seam_action() = [&](std::string_view stage) {
        if (stage != "directory-opened" || moved) return;
        std::error_code ec;
        fs::rename(design / "a", tmp.path / "away", ec);
        if (ec) return;
        fs::create_directories(design / "a", ec);
        fs::create_hard_link(tmp.path / "away" / "art.png", design / "a" / "art.png", ec);
        moved = !ec;
    };
    const auto read = read_contained_asset(design / "a" / "art.png", design);
    seam_action() = nullptr;
    CHECK(moved);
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
    const auto loose = read_contained_asset(design / named, fs::path{});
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

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
