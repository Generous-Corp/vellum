// Checks that DesignIR asset collection keeps a design to its own directory:
// a local path that resolves outside it is refused before anything is looked
// up or read, the same way whether the file exists, and a file inside it still
// resolves. Also checks which directory network-fetched assets are cached in.

#include "framework_test.hpp"

#include <vellum/view/design_ir.hpp>
#include <vellum/view/design_ir_io.hpp>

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
