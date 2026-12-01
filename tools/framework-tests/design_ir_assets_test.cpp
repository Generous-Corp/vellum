// Checks that DesignIR asset collection keeps a design to its own directory:
// a local path that resolves outside it is refused before anything is looked
// up or read, the same way whether the file exists, and a file inside it still
// resolves. Also checks which directory network-fetched assets are cached in.

#include "framework_test.hpp"

#include <vellum/view/design_ir.hpp>
#include <vellum/runtime/crypto.hpp>
#include <vellum/view/design_ir_io.hpp>

#include <atomic>
#include <thread>

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <string>
#include <system_error>
#include <vector>

#include <unistd.h>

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

FRAMEWORK_TEST(the_host_chooses_the_asset_cache_directory) {
    DesignIrAssetOptions options;
    options.cache_directory = "/host/chosen/cache";
    CHECK(effective_asset_cache_directory(options) == fs::path("/host/chosen/cache"));

    options.cache_directory.clear();
    CHECK(!effective_asset_cache_directory(options).empty());
    CHECK(effective_asset_cache_directory(options) != fs::path("/host/chosen/cache"));
}

} // namespace

int main() { return framework_test::run_all(); }
