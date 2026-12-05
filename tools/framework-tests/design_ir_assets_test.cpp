// Checks that DesignIR asset collection keeps a design to its own directory:
// a local path that resolves outside it is refused before anything is looked
// up or read, the same way whether the file exists, and a file inside it still
// resolves. Also checks which directory network-fetched assets are cached in,
// that image enrichment reads a manifest file only inside the design, and that
// a cleaned knob disc written to the host cache records its full digest.

#include "framework_test.hpp"

#include <vellum/view/design_ir.hpp>
#include <vellum/runtime/crypto.hpp>
#include <vellum/view/design_ir_io.hpp>
#include <vellum/view/design_import.hpp>

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <thread>

#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <optional>
#include <fstream>
#include <iterator>
#include <string>
#include <system_error>
#include <vector>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/syscall.h>
#endif

using namespace vellum::view;
namespace fs = std::filesystem;

namespace {

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& label) {
        path = fs::temp_directory_path() /
               ("vellum-design-ir-assets-" + label + "-" + std::to_string(::getpid()));
        std::error_code ec;
        fs::remove_all(path, ec);
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void write_bytes(const fs::path& path, const std::string& bytes) {
    fs::create_directories(path.parent_path());
    std::ofstream out(path, std::ios::binary);
    out << bytes;
}

bool has_diagnostic(const IRAssetRef& asset, const std::string& code) {
    for (const auto& diagnostic : asset.diagnostics)
        if (diagnostic.code == code) return true;
    return false;
}

IRAssetManifest collect_image(const std::string& src, const fs::path& base) {
    DesignIR ir;
    ir.root.type = "image";
    ir.root.attributes["src"] = src;
    DesignIrAssetOptions options;
    options.base_directory = base;
    return collect_design_ir_assets(ir, options);
}

const std::string kPng = std::string("\x89PNG\r\n\x1a\n", 8);

FRAMEWORK_TEST(collection_refuses_a_path_outside_the_design_before_reading_it) {
    TempDir tmp("escape");
    const auto design = tmp.path / "design";
    fs::create_directories(design);
    write_bytes(tmp.path / "outside.png", kPng + "secret-bytes");
    write_bytes(tmp.path / "design-evil" / "art.png", kPng + "evil-bytes");

    // An existing outside file, a missing one, an absolute path, a file:// URI
    // and a sibling sharing the design's name prefix are all refused alike.
    const std::vector<std::string> sources = {
        "../outside.png",
        "../absent.png",
        (tmp.path / "outside.png").string(),
        "file://" + (tmp.path / "outside.png").string(),
        (tmp.path / "design-evil" / "art.png").string(),
    };
    for (const auto& src : sources) {
        const auto manifest = collect_image(src, design);
        CHECK(manifest.assets.size() == 1);
        if (manifest.assets.size() != 1) continue;
        const auto& asset = manifest.assets[0];
        CHECK(has_diagnostic(asset, "asset-outside-design"));
        CHECK(!has_diagnostic(asset, "asset-unresolved"));
        CHECK(asset.content_hash.empty());
        CHECK(!asset.local_path.has_value());
    }
}

FRAMEWORK_TEST(collection_refuses_a_symlink_inside_the_design_that_points_out) {
    TempDir tmp("symlink");
    const auto design = tmp.path / "design";
    fs::create_directories(design);
    write_bytes(tmp.path / "outside.png", kPng + "secret-bytes");
    std::error_code ec;
    fs::create_symlink(tmp.path / "outside.png", design / "link.png", ec);
    CHECK(!ec);

    const auto manifest = collect_image("link.png", design);
    CHECK(manifest.assets.size() == 1);
    if (manifest.assets.size() != 1) return;
    CHECK(has_diagnostic(manifest.assets[0], "asset-outside-design"));
    CHECK(manifest.assets[0].content_hash.empty());
}

std::vector<std::string> diagnostic_codes(const IRAssetManifest& manifest) {
    std::vector<std::string> codes;
    for (const auto& asset : manifest.assets)
        for (const auto& diagnostic : asset.diagnostics) codes.push_back(diagnostic.code);
    return codes;
}

FRAMEWORK_TEST(a_dangling_outward_symlink_is_refused_like_an_existing_one) {
    TempDir tmp("dangling");
    const auto design = tmp.path / "design";
    fs::create_directories(design);
    write_bytes(tmp.path / "outside.png", kPng + "secret-bytes");
    std::error_code ec;
    fs::create_symlink(tmp.path / "outside.png", design / "present.png", ec);
    CHECK(!ec);
    fs::create_symlink(tmp.path / "absent.png", design / "dangling.png", ec);
    CHECK(!ec);

    const auto present = collect_image("present.png", design);
    const auto dangling = collect_image("dangling.png", design);
    CHECK(diagnostic_codes(present) == std::vector<std::string>{"asset-outside-design"});
    CHECK(diagnostic_codes(dangling) == std::vector<std::string>{"asset-outside-design"});
}

FRAMEWORK_TEST(a_symlinked_directory_inside_the_design_cannot_lead_out) {
    TempDir tmp("intermediate");
    const auto design = tmp.path / "design";
    fs::create_directories(design);
    write_bytes(tmp.path / "elsewhere" / "deep" / "art.png", kPng + "secret-bytes");
    write_bytes(tmp.path / "elsewhere" / "inside.png", kPng + "secret-bytes");
    write_bytes(design / "inside.png", kPng + "design-bytes");
    std::error_code ec;
    fs::create_symlink(tmp.path / "elsewhere" / "deep", design / "sub", ec);
    CHECK(!ec);

    // `sub/art.png` walks through the link; `sub/../inside.png` reads as the
    // design's own file when spelled, but `..` applies to the link's target.
    for (const std::string src : {std::string("sub/art.png"), std::string("sub/../inside.png"),
                                  std::string("sub/missing.png")}) {
        const auto manifest = collect_image(src, design);
        CHECK(diagnostic_codes(manifest) == std::vector<std::string>{"asset-outside-design"});
        CHECK(manifest.assets.size() == 1 && manifest.assets[0].content_hash.empty());
    }
}

FRAMEWORK_TEST(dot_dot_past_a_real_subdirectory_is_refused_whether_or_not_the_file_exists) {
    TempDir tmp("dotdot");
    const auto design = tmp.path / "design";
    fs::create_directories(design / "sub");
    write_bytes(tmp.path / "x.png", kPng + "secret-bytes");

    const auto present = collect_image("sub/../../x.png", design);
    const auto absent = collect_image("sub/../../y.png", design);
    CHECK(diagnostic_codes(present) == std::vector<std::string>{"asset-outside-design"});
    CHECK(diagnostic_codes(absent) == std::vector<std::string>{"asset-outside-design"});
    CHECK(present.assets.size() == 1 && present.assets[0].content_hash.empty());
    CHECK(present.assets.size() == 1 && !present.assets[0].local_path.has_value());
}

FRAMEWORK_TEST(a_file_uri_with_a_host_is_refused) {
    TempDir tmp("file-host");
    const auto design = tmp.path / "design";
    fs::create_directories(design);
    const auto manifest = collect_image("file://server/share/art.png", design);
    CHECK(diagnostic_codes(manifest) == std::vector<std::string>{"asset-outside-design"});
}

FRAMEWORK_TEST(a_file_swapped_for_an_outward_symlink_is_never_read) {
    TempDir tmp("swap");
    const auto design = tmp.path / "design";
    fs::create_directories(design);
    const std::string secret = kPng + "secret-bytes";
    write_bytes(tmp.path / "secret.png", secret);
    write_bytes(design / "swap.png", kPng + "design-bytes");
    const auto secret_hash = vellum::runtime::sha256_hex(std::string_view(secret));

    // Another process replaces the design's file with an outward symlink and
    // back, as fast as it can, while the importer checks and reads it.
    std::atomic<bool> stop{false};
    std::thread swapper([&] {
        std::error_code ec;
        while (!stop.load()) {
            fs::create_symlink(tmp.path / "secret.png", design / ".link", ec);
            fs::rename(design / ".link", design / "swap.png", ec);
            write_bytes(design / ".file", kPng + "design-bytes");
            fs::rename(design / ".file", design / "swap.png", ec);
        }
    });
    int leaked = 0;
    for (int i = 0; i < 3000; ++i) {
        const auto manifest = collect_image("swap.png", design);
        for (const auto& asset : manifest.assets)
            if (asset.content_hash == secret_hash) ++leaked;
    }
    stop = true;
    swapper.join();
    CHECK(leaked == 0);
}

// Atomically exchanges two entries of the directory `dir_fd`, so neither name
// is ever missing. Works on whichever path the directory has at the time.
bool exchange_entries(int dir_fd, const char* a, const char* b) {
#if defined(__APPLE__)
    return ::renameatx_np(dir_fd, a, dir_fd, b, RENAME_SWAP) == 0;
#elif defined(__linux__) && defined(SYS_renameat2)
    constexpr unsigned kRenameExchange = 1u << 1;
    return ::syscall(SYS_renameat2, dir_fd, a, dir_fd, b, kRenameExchange) == 0;
#else
    (void)dir_fd, (void)a, (void)b;
    return false;
#endif
}

// Whether `dir` supports atomically exchanging two of its entries. A setup
// step that fails is a failure of the test; only an exchange the platform or
// filesystem does not offer skips the case that needs it.
bool exchange_supported(const fs::path& dir) {
    write_bytes(dir / ".probe-a", "a");
    write_bytes(dir / ".probe-b", "b");
    std::error_code ec;
    const bool written = fs::is_regular_file(dir / ".probe-a", ec) &&
                         fs::is_regular_file(dir / ".probe-b", ec);
    CHECK(written);
    const int fd = ::open(dir.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    CHECK(fd >= 0);
    bool ok = false;
    if (written && fd >= 0) {
        errno = 0;
        ok = exchange_entries(fd, ".probe-a", ".probe-b");
        if (!ok) {
            const int error = errno;
            // Not offered here: no exchange in this build, or the filesystem
            // refuses it. Any other error is a failure.
            const bool unsupported = error == ENOTSUP || error == EINVAL || error == ENOSYS ||
                                     error == EOPNOTSUPP || error == 0;
            CHECK(unsupported);
            if (unsupported) framework_test::skip_case("no atomic exchange here");
        }
    }
    if (fd >= 0) ::close(fd);
    fs::remove(dir / ".probe-a", ec);
    fs::remove(dir / ".probe-b", ec);
    return ok;
}

// Outcome counts from reading one asset over and over while the tree races.
struct RaceTally {
    long reads = 0;
    long inside = 0;
    long refused = 0;
    long missing = 0;
    long escaped = 0;
};

void tally_read(RaceTally& tally, const IRAssetManifest& manifest, const std::string& inside_hash,
                const std::string& secret_hash) {
    ++tally.reads;
    for (const auto& asset : manifest.assets) {
        if (asset.content_hash == secret_hash) ++tally.escaped;
        else if (asset.content_hash == inside_hash) ++tally.inside;
        else if (has_diagnostic(asset, "asset-outside-design")) ++tally.refused;
        else ++tally.missing;
    }
}

constexpr auto kRaceDuration = std::chrono::seconds(1);
// A walk lands inside a moved directory only a few times a second, so that race
// runs longer to catch it on every run.
constexpr auto kMovedOutRaceDuration = std::chrono::seconds(3);
constexpr long kRaceMaxReads = 200000;

FRAMEWORK_TEST(a_directory_swapped_for_an_outward_symlink_is_never_read_through) {
    TempDir tmp("swap-dir");
    if (!exchange_supported(tmp.path)) return;
    const auto design = tmp.path / "design";
    const std::string inside = kPng + "design-bytes";
    const std::string secret = kPng + "secret-bytes";
    write_bytes(design / "sub" / "art.png", inside);
    write_bytes(tmp.path / "out" / "art.png", secret);
    std::error_code ec;
    fs::create_symlink(tmp.path / "out", design / ".staged", ec);
    CHECK(!ec);
    const auto inside_hash = vellum::runtime::sha256_hex(std::string_view(inside));
    const auto secret_hash = vellum::runtime::sha256_hex(std::string_view(secret));

    // Another process exchanges the design's subdirectory with an outward
    // symlink of the same name, as fast as it can, while the importer reads a
    // file beneath it.
    const int design_fd = ::open(design.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    CHECK(design_fd >= 0);
    std::atomic<bool> stop{false};
    std::atomic<long> swaps{0};
    std::thread swapper([&] {
        while (!stop.load())
            if (exchange_entries(design_fd, "sub", ".staged")) ++swaps;
    });
    RaceTally tally;
    const auto deadline = std::chrono::steady_clock::now() + kRaceDuration;
    while (std::chrono::steady_clock::now() < deadline && tally.reads < kRaceMaxReads)
        tally_read(tally, collect_image("sub/art.png", design), inside_hash, secret_hash);
    stop = true;
    swapper.join();
    ::close(design_fd);
    std::fprintf(stderr,
                 "  intermediate swap: %ld reads, %ld swaps, %ld inside, %ld refused, "
                 "%ld missing, %ld escaped\n",
                 tally.reads, swaps.load(), tally.inside, tally.refused, tally.missing,
                 tally.escaped);
    // The race ran: the swapper swapped, and reads saw both trees.
    CHECK(swaps.load() > 0);
    CHECK(tally.inside > 0);
    CHECK(tally.refused > 0);
    CHECK(tally.escaped == 0);
}

FRAMEWORK_TEST(renaming_the_design_directory_during_a_read_never_reads_outside) {
    TempDir tmp("swap-base");
    if (!exchange_supported(tmp.path)) return;
    const auto design = tmp.path / "design";
    const std::string inside = kPng + "design-bytes";
    const std::string secret = kPng + "secret-bytes";
    write_bytes(design / "sub" / "art.png", inside);
    // The secret sits only at out/art.png, and `out` has no `sub`. The reader's
    // boundary is whichever directory is named `design` when it opens it, so
    // a read that opens `out` there finds no sub/art.png and is missing; the
    // secret is reached only by escaping the directory it opened. A race
    // cannot tell a read of a directory that was renamed onto `design` from an
    // escape, so this test gives `out` no such file; the exchange at the exact
    // moment the directory is opened is covered by the reader's seam tests.
    write_bytes(tmp.path / "out" / "art.png", secret);
    std::error_code ec;
    fs::create_symlink(tmp.path / "out", design / ".staged", ec);
    CHECK(!ec);
    const auto inside_hash = vellum::runtime::sha256_hex(std::string_view(inside));
    const auto secret_hash = vellum::runtime::sha256_hex(std::string_view(secret));

    // One process exchanges the design's subdirectory with an outward symlink;
    // another exchanges the design directory itself with the outside one, so a
    // check that looks up the design or an ancestor by name after the open can
    // find the design where the outside directory was.
    const int design_fd = ::open(design.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    const int parent_fd = ::open(tmp.path.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    CHECK(design_fd >= 0 && parent_fd >= 0);
    std::atomic<bool> stop{false};
    std::atomic<long> inner_swaps{0};
    std::atomic<long> outer_swaps{0};
    std::thread inner([&] {
        while (!stop.load())
            if (exchange_entries(design_fd, "sub", ".staged")) ++inner_swaps;
    });
    std::thread outer([&] {
        while (!stop.load())
            if (exchange_entries(parent_fd, "design", "out")) ++outer_swaps;
    });
    RaceTally tally;
    const auto deadline = std::chrono::steady_clock::now() + kRaceDuration;
    while (std::chrono::steady_clock::now() < deadline && tally.reads < kRaceMaxReads)
        tally_read(tally, collect_image("sub/art.png", design), inside_hash, secret_hash);
    stop = true;
    inner.join();
    outer.join();
    ::close(design_fd);
    ::close(parent_fd);
    std::fprintf(stderr,
                 "  design rename: %ld reads, %ld inner swaps, %ld outer swaps, %ld inside, "
                 "%ld refused, %ld missing, %ld escaped\n",
                 tally.reads, inner_swaps.load(), outer_swaps.load(), tally.inside,
                 tally.refused, tally.missing, tally.escaped);
    CHECK(inner_swaps.load() > 0);
    CHECK(outer_swaps.load() > 0);
    CHECK(tally.inside > 0);
    CHECK(tally.escaped == 0);
}

FRAMEWORK_TEST(a_directory_moved_out_of_the_design_mid_read_is_never_read_through) {
    TempDir tmp("move-out");
    if (!exchange_supported(tmp.path)) return;
    const auto design = tmp.path / "design";
    const std::string inside = kPng + "design-bytes";
    const std::string secret = kPng + "secret-bytes";
    // A deep path keeps the walk inside `a` long enough for the race to land.
    std::string deep = "a";
    for (int i = 0; i < 24; ++i) deep += "/d" + std::to_string(i);
    const std::string asset = deep + "/art.png";
    const std::string moved_asset = "away" + asset.substr(1);
    write_bytes(design / asset, inside);
    write_bytes(tmp.path / "secret.png", secret);
    const auto inside_hash = vellum::runtime::sha256_hex(std::string_view(inside));
    const auto secret_hash = vellum::runtime::sha256_hex(std::string_view(secret));

    // Another process moves design/a out of the design, exchanges the file at
    // the end of the path with an outside one, then undoes both, as fast as it
    // can. The secret is never inside the design, so a read that returns it
    // walked on through a directory after it had left the tree.
    const int parent_fd = ::open(tmp.path.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    CHECK(parent_fd >= 0);
    std::atomic<bool> stop{false};
    std::atomic<long> cycles{0};
    std::atomic<bool> unrestored{false};
    std::thread mover([&] {
        while (!stop.load()) {
            if (::renameat(parent_fd, "design/a", parent_fd, "away") != 0) continue;
            const bool swapped = exchange_entries(parent_fd, moved_asset.c_str(), "secret.png");
            // Both reversals must succeed for the tree to be as it was; only
            // a cycle that put everything back counts.
            const bool unswapped =
                !swapped || exchange_entries(parent_fd, moved_asset.c_str(), "secret.png");
            const bool returned = ::renameat(parent_fd, "away", parent_fd, "design/a") == 0;
            if (!unswapped || !returned) {
                unrestored = true;
                break;
            }
            if (swapped) ++cycles;
        }
    });
    RaceTally tally;
    const auto deadline = std::chrono::steady_clock::now() + kMovedOutRaceDuration;
    while (std::chrono::steady_clock::now() < deadline && tally.reads < kRaceMaxReads)
        tally_read(tally, collect_image(asset, design), inside_hash, secret_hash);
    stop = true;
    mover.join();
    ::close(parent_fd);
    std::fprintf(stderr,
                 "  moved out: %ld reads, %ld cycles, %ld inside, %ld refused, %ld missing, "
                 "%ld escaped\n",
                 tally.reads, cycles.load(), tally.inside, tally.refused, tally.missing,
                 tally.escaped);
    CHECK(!unrestored.load());
    CHECK(cycles.load() > 0);
    CHECK(tally.inside > 0);
    CHECK(tally.escaped == 0);
}

// The image `src` collected through the design's directory as opened.
IRAssetManifest collect_image_through(const std::string& src, const fs::path& base,
                                      std::shared_ptr<const DesignDirectory> directory) {
    DesignIR ir;
    ir.root.type = "image";
    ir.root.attributes["src"] = src;
    DesignIrAssetOptions options;
    options.base_directory = base;
    options.directory = std::move(directory);
    return collect_design_ir_assets(ir, options);
}

// A directory renamed onto the design's path after the design was opened is
// not the design: collection through the opened directory refuses every
// asset rather than read the replacement's files, or the original's under a
// name that no longer leads to it.
FRAMEWORK_TEST(a_directory_renamed_onto_the_design_after_it_opened_is_refused) {
    TempDir tmp("reopened");
    const auto design = tmp.path / "design";
    const std::string inside = kPng + "design-bytes";
    const std::string secret = kPng + "secret-bytes";
    write_bytes(design / "art.png", inside);
    write_bytes(tmp.path / "out" / "art.png", secret);
    const auto inside_hash = vellum::runtime::sha256_hex(std::string_view(inside));
    const auto secret_hash = vellum::runtime::sha256_hex(std::string_view(secret));

    // Unchanged, the opened directory reads its file.
    const auto unchanged = collect_image_through("art.png", design, open_design_directory(design));
    CHECK(unchanged.assets.size() == 1 && unchanged.assets[0].content_hash == inside_hash);

    const auto opened = open_design_directory(design);
    std::error_code ec;
    fs::rename(design, tmp.path / "was-design", ec);
    CHECK(!ec);
    fs::rename(tmp.path / "out", design, ec);
    CHECK(!ec);
    const auto manifest = collect_image_through("art.png", design, opened);
    CHECK(diagnostic_codes(manifest) == std::vector<std::string>{"asset-outside-design"});
    CHECK(manifest.assets.size() == 1 && manifest.assets[0].content_hash.empty());
    for (const auto& asset : manifest.assets) {
        CHECK(asset.content_hash != secret_hash);
        CHECK(asset.content_hash != inside_hash);
    }
}

// A design directory that did not open reads nothing, even once a directory
// appears at its path.
FRAMEWORK_TEST(a_design_directory_that_did_not_open_reads_nothing) {
    TempDir tmp("unopened");
    const auto design = tmp.path / "design";
    const auto opened = open_design_directory(design);
    write_bytes(design / "art.png", kPng + "late-bytes");
    const auto manifest = collect_image_through("art.png", design, opened);
    CHECK(manifest.assets.size() == 1 && manifest.assets[0].content_hash.empty());
    CHECK(!diagnostic_codes(manifest).empty());
}

FRAMEWORK_TEST(a_search_only_directory_still_leads_to_its_files) {
    TempDir tmp("search-only");
    const auto design = tmp.path / "design";
    write_bytes(design / "locked" / "art.png", kPng + "locked-bytes");
    // Traversal without listing, on a directory inside the design and on the
    // design directory itself.
    CHECK(::chmod((design / "locked").c_str(), 0111) == 0);
    const auto inner = collect_image("locked/art.png", design);
    CHECK(::chmod(design.c_str(), 0111) == 0);
    const auto both = collect_image("locked/art.png", design);
    ::chmod(design.c_str(), 0755);
    ::chmod((design / "locked").c_str(), 0755);
    for (const auto* manifest : {&inner, &both}) {
        CHECK(diagnostic_codes(*manifest).empty());
        CHECK(manifest->assets.size() == 1 && !manifest->assets[0].content_hash.empty());
    }
}

FRAMEWORK_TEST(the_design_directory_itself_reads_as_missing) {
    TempDir tmp("self");
    const auto design = tmp.path / "design";
    write_bytes(design / "art.png", kPng + "design-bytes");
    for (const std::string src : {std::string("."), design.string()}) {
        const auto manifest = collect_image(src, design);
        CHECK(diagnostic_codes(manifest) == std::vector<std::string>{"asset-unresolved"});
        CHECK(manifest.assets.size() == 1 && manifest.assets[0].content_hash.empty());
    }
}

FRAMEWORK_TEST(a_path_with_a_nul_byte_is_refused) {
    TempDir tmp("nul");
    const auto design = tmp.path / "design";
    write_bytes(design / "art.png", kPng + "design-bytes");
    write_bytes(tmp.path / "secret.png", kPng + "secret-bytes");
    // The kernel would stop reading each name at the NUL, so these would open
    // a file other than the one the path names.
    for (const std::string src : {std::string("art.png\0junk", 12),
                                  std::string("art.png\0../../secret.png", 24)}) {
        const auto manifest = collect_image(src, design);
        CHECK(diagnostic_codes(manifest) == std::vector<std::string>{"asset-outside-design"});
        CHECK(manifest.assets.size() == 1 && manifest.assets[0].content_hash.empty());
    }
}

FRAMEWORK_TEST(a_hard_linked_design_file_loads_with_a_warning) {
    TempDir tmp("hard-link");
    const auto design = tmp.path / "design";
    write_bytes(tmp.path / "outside.png", kPng + "outside-bytes");
    write_bytes(design / "single.png", kPng + "single-bytes");
    fs::create_directories(design);
    std::error_code ec;
    fs::create_hard_link(tmp.path / "outside.png", design / "linked.png", ec);
    CHECK(!ec);

    // No path or descriptor check can tell a hard link from an ordinary file,
    // so it loads, and says its bytes may come from outside the design.
    const auto linked = collect_image("linked.png", design);
    // A failure here names its cause: the codes the collection produced and
    // what the filesystem says about the two names.
    if (diagnostic_codes(linked) != std::vector<std::string>{"asset-hard-linked"} ||
        linked.assets.size() != 1 || linked.assets[0].content_hash.empty()) {
        std::string codes;
        for (const auto& code : diagnostic_codes(linked)) codes += code + " ";
        std::error_code count_error;
        const auto link_count = fs::hard_link_count(design / "linked.png", count_error);
        std::printf("hard-link case: diagnostic codes [%s], assets %zu, hash empty %d, "
                    "hard_link_count %s\n",
                    codes.c_str(), linked.assets.size(),
                    linked.assets.empty() ? -1 : (linked.assets[0].content_hash.empty() ? 1 : 0),
                    count_error ? ("error: " + count_error.message()).c_str()
                                : std::to_string(link_count).c_str());
    }
    CHECK(diagnostic_codes(linked) == std::vector<std::string>{"asset-hard-linked"});
    CHECK(linked.assets.size() == 1 && !linked.assets[0].content_hash.empty());
    const auto single = collect_image("single.png", design);
    CHECK(diagnostic_codes(single).empty());
    CHECK(single.assets.size() == 1 && !single.assets[0].content_hash.empty());
}

FRAMEWORK_TEST(collection_still_resolves_a_file_inside_the_design) {
    TempDir tmp("inside");
    const auto design = tmp.path / "design";
    write_bytes(design / "art" / "knob.png", kPng + "knob-bytes");

    for (const std::string src : {std::string("art/knob.png"), (design / "art/knob.png").string()}) {
        const auto manifest = collect_image(src, design);
        CHECK(manifest.assets.size() == 1);
        if (manifest.assets.size() != 1) continue;
        const auto& asset = manifest.assets[0];
        CHECK(!has_diagnostic(asset, "asset-outside-design"));
        CHECK(!asset.content_hash.empty());
        CHECK(asset.local_path.value_or("") == "art/knob.png");
    }
}

FRAMEWORK_TEST(collection_without_a_design_directory_records_the_absolute_path) {
    TempDir tmp("no-base");
    const auto file = tmp.path / "loose.png";
    write_bytes(file, kPng + "loose-bytes");

    const auto manifest = collect_image(file.string(), {});
    CHECK(manifest.assets.size() == 1);
    if (manifest.assets.size() != 1) return;
    CHECK(!has_diagnostic(manifest.assets[0], "asset-outside-design"));
    CHECK(!manifest.assets[0].content_hash.empty());
}

// A minimal valid RGBA PNG: one stored (uncompressed) deflate block, so the
// importer's own decoder reads it without any encoder in the test.
std::string tiny_rgba_png(int width, int height, std::uint8_t alpha) {
    auto crc32 = [](const std::string& data) {
        std::uint32_t c = 0xFFFFFFFFu;
        for (unsigned char byte : data) {
            c ^= byte;
            for (int k = 0; k < 8; ++k) c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
        }
        return c ^ 0xFFFFFFFFu;
    };
    auto be32 = [](std::uint32_t v) {
        return std::string{static_cast<char>(v >> 24), static_cast<char>(v >> 16),
                           static_cast<char>(v >> 8), static_cast<char>(v)};
    };
    auto chunk = [&](const std::string& type, const std::string& data) {
        return be32(static_cast<std::uint32_t>(data.size())) + type + data + be32(crc32(type + data));
    };
    std::string raw;
    for (int y = 0; y < height; ++y) {
        raw.push_back('\0');
        for (int x = 0; x < width; ++x) {
            raw.push_back(static_cast<char>(200));
            raw.push_back(static_cast<char>(120));
            raw.push_back(static_cast<char>(40));
            raw.push_back(static_cast<char>(alpha));
        }
    }
    std::uint32_t a = 1, b = 0;
    for (unsigned char byte : raw) {
        a = (a + byte) % 65521;
        b = (b + a) % 65521;
    }
    const auto len = static_cast<std::uint16_t>(raw.size());
    std::string zlib = {static_cast<char>(0x78), static_cast<char>(0x01), static_cast<char>(0x01),
                        static_cast<char>(len & 0xFF), static_cast<char>(len >> 8),
                        static_cast<char>(~len & 0xFF), static_cast<char>((~len >> 8) & 0xFF)};
    zlib += raw + be32((b << 16) | a);
    std::string ihdr = be32(static_cast<std::uint32_t>(width)) +
                       be32(static_cast<std::uint32_t>(height));
    ihdr += std::string{8, 6, 0, 0, 0};
    return std::string("\x89PNG\r\n\x1a\n", 8) + chunk("IHDR", ihdr) + chunk("IDAT", zlib) +
           chunk("IEND", "");
}

// An image node naming manifest asset "art", whose recorded local_path is `local_path`.
std::optional<std::string> enriched_asset_path(const std::string& local_path, const fs::path& base,
                                               DesignIR* out = nullptr) {
    DesignIR ir;
    ir.root.type = "frame";
    IRNode image;
    image.type = "image";
    image.attributes["asset_ref"] = "art";
    ir.root.children.push_back(image);
    IRAssetManifest manifest;
    IRAssetRef asset;
    asset.asset_id = "art";
    asset.local_path = local_path;
    manifest.assets.push_back(asset);
    enrich_imported_image_asset_metadata(ir, manifest, base.string());
    const auto& node = ir.root.children[0];
    std::optional<std::string> found;
    if (auto it = node.attributes.find("asset_path"); it != node.attributes.end())
        found = it->second;
    if (out != nullptr) *out = ir;
    return found;
}

FRAMEWORK_TEST(enrichment_reads_no_manifest_file_outside_the_design) {
    TempDir tmp("enrich-escape");
    const auto design = tmp.path / "design";
    fs::create_directories(design);
    write_bytes(tmp.path / "outside.png", tiny_rgba_png(4, 4, 255));
    std::error_code ec;
    fs::create_symlink(tmp.path / "outside.png", design / "link.png", ec);
    CHECK(!ec);
    fs::create_symlink(tmp.path / "absent.png", design / "dangling.png", ec);
    CHECK(!ec);

    // An outside path, an outward symlink and a dangling outward symlink all
    // leave the node without an asset path or anything read from the file.
    for (const std::string local : {std::string("../outside.png"),
                                    (tmp.path / "outside.png").string(), std::string("link.png"),
                                    std::string("dangling.png")}) {
        DesignIR ir;
        CHECK(!enriched_asset_path(local, design, &ir).has_value());
        CHECK(!ir.root.children[0].attributes.contains("png_natural_w"));
    }
}

FRAMEWORK_TEST(enrichment_still_reads_a_manifest_file_inside_the_design) {
    TempDir tmp("enrich-inside");
    const auto design = tmp.path / "design";
    write_bytes(design / "art" / "disc.png", tiny_rgba_png(6, 5, 255));

    DesignIR ir;
    const auto path = enriched_asset_path("art/disc.png", design, &ir);
    CHECK(path.has_value());
    CHECK(path && fs::path(*path).filename() == "disc.png");
    CHECK(ir.root.children[0].attributes["png_natural_w"] == "6");
    CHECK(ir.root.children[0].attributes["png_natural_h"] == "5");
}

// Points HOME at `path` for the scope, restoring the previous value after.
struct ScopedHome {
    std::optional<std::string> saved;
    explicit ScopedHome(const fs::path& path) {
        if (const char* prior = std::getenv("HOME")) saved = prior;
        fs::create_directories(path);
        ::setenv("HOME", path.c_str(), 1);
    }
    ~ScopedHome() {
        if (saved) ::setenv("HOME", saved->c_str(), 1);
        else ::unsetenv("HOME");
    }
};

FRAMEWORK_TEST(a_cleaned_knob_disc_in_the_host_cache_records_its_full_digest) {
    TempDir tmp("knob-clean");
    const auto design = tmp.path / "design";
    write_bytes(design / "disc.png", tiny_rgba_png(8, 8, 255));
    // The default cache lives under HOME, so a temporary HOME keeps the
    // cleaned disc out of the real one unless the host names another cache.
    const ScopedHome home(tmp.path / "home");
    const auto cache = effective_asset_cache_directory();

    DesignIR ir;
    ir.root.type = "frame";
    IRNode knob;
    knob.type = "frame";
    knob.audio_widget = AudioWidgetType::knob;
    knob.attributes["asset_ref"] = "disc";
    knob.attributes["knob_ind_r_out"] = "0.9";
    knob.style.render_bounds = IRStyle::RenderBounds{8, 8, 0, 0};
    ir.root.children.push_back(knob);
    IRAssetManifest manifest;
    IRAssetRef asset;
    asset.asset_id = "disc";
    asset.local_path = "disc.png";
    manifest.assets.push_back(asset);
    enrich_imported_image_asset_metadata(ir, manifest, design.string());

    const auto& node = ir.root.children[0];
    const auto path = node.attributes.find("asset_path");
    const auto digest = node.attributes.find("asset_sha256");
    CHECK(path != node.attributes.end() && digest != node.attributes.end());
    if (path == node.attributes.end() || digest == node.attributes.end()) return;
    CHECK(fs::path(path->second).parent_path() == cache);
    CHECK(fs::path(path->second).filename().string().rfind("knobclean_", 0) == 0);
    std::ifstream in(path->second, std::ios::binary);
    const std::string bytes((std::istreambuf_iterator<char>(in)), {});
    CHECK(digest->second.size() == 64);
    CHECK(digest->second == vellum::runtime::sha256_hex(std::string_view(bytes)));
    in.close();
    std::error_code ec;
    fs::remove(path->second, ec);
}

// Restores the working directory when the scope ends.
struct ScopedCwd {
    fs::path saved = fs::current_path();
    explicit ScopedCwd(const fs::path& path) { fs::current_path(path); }
    ~ScopedCwd() {
        std::error_code ec;
        fs::current_path(saved, ec);
    }
};

FRAMEWORK_TEST(a_relative_design_directory_still_reads_inside_files) {
    TempDir tmp("relative-base");
    write_bytes(tmp.path / "design" / "art" / "knob.png", kPng + "knob-bytes");
    write_bytes(tmp.path / "design" / "art" / "disc.png", tiny_rgba_png(6, 5, 255));
    const ScopedCwd cwd(tmp.path);

    // Collection, with the base spelled relative to the working directory.
    const auto manifest = collect_image("art/knob.png", "design");
    CHECK(manifest.assets.size() == 1);
    if (manifest.assets.size() == 1) {
        CHECK(!manifest.assets[0].content_hash.empty());
        CHECK(manifest.assets[0].local_path.value_or("") == "art/knob.png");
    }
    // Manifest resolution through image enrichment.
    DesignIR ir;
    CHECK(enriched_asset_path("art/disc.png", "design", &ir).has_value());
    CHECK(ir.root.children[0].attributes["png_natural_w"] == "6");
}

FRAMEWORK_TEST(an_in_design_symlink_to_an_in_design_file_still_resolves) {
    TempDir tmp("inside-link");
    const auto design = tmp.path / "design";
    write_bytes(design / "art" / "knob.png", kPng + "knob-bytes");
    std::error_code ec;
    fs::create_symlink(design / "art" / "knob.png", design / "link.png", ec);
    CHECK(!ec);
    // A symlinked directory inside the design leads to the same file.
    fs::create_symlink(design / "art", design / "linked-art", ec);
    CHECK(!ec);
    fs::create_symlink("../art", design / "art" / "self", ec);
    CHECK(!ec);
    for (const std::string src : {std::string("link.png"), std::string("linked-art/knob.png"),
                                  std::string("art/self/knob.png")}) {
        const auto manifest = collect_image(src, design);
        CHECK(diagnostic_codes(manifest).empty());
        CHECK(manifest.assets.size() == 1 && !manifest.assets[0].content_hash.empty());
    }
}

FRAMEWORK_TEST(a_fifo_or_directory_leaf_inside_the_design_reads_as_missing) {
    TempDir tmp("special-leaf");
    const auto design = tmp.path / "design";
    fs::create_directories(design / "folder.png");
    CHECK(::mkfifo((design / "pipe.png").c_str(), 0600) == 0);
    // Neither blocks, and neither is read as an asset.
    for (const std::string src : {std::string("pipe.png"), std::string("folder.png")}) {
        const auto manifest = collect_image(src, design);
        CHECK(diagnostic_codes(manifest) == std::vector<std::string>{"asset-unresolved"});
        CHECK(manifest.assets.size() == 1 && manifest.assets[0].content_hash.empty());
    }
}

FRAMEWORK_TEST(the_host_chooses_the_asset_cache_directory) {
    DesignIrAssetOptions options;
    options.cache_directory = "/host/chosen/cache";
    CHECK(effective_asset_cache_directory(options) == fs::path("/host/chosen/cache"));

    options.cache_directory.clear();
    CHECK(!effective_asset_cache_directory(options).empty());
    CHECK(effective_asset_cache_directory(options) != fs::path("/host/chosen/cache"));
}

} // namespace

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
