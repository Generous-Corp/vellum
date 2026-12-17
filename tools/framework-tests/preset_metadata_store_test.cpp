// The preset metadata store keeps edits another instance made: a cleared
// program map stays cleared, a removed record does not come back, a record
// created elsewhere can still be erased or moved, and a tag taken from find()
// stays valid while the edit that moves it runs.

#include "framework_test.hpp"

#include <vellum/state/preset_metadata_store.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <filesystem>
#include <string>

namespace {

using vellum::state::PresetMetadataStore;
namespace fs = std::filesystem;

struct TempDir {
    fs::path path;
    TempDir() {
        static std::atomic<int> counter{0};
        path = fs::temp_directory_path() /
               ("vellum-preset-metadata-" +
                std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) + "-" +
                std::to_string(counter++));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    fs::path file() const { return path / "metadata.json"; }
};

// Every edit lands in one clock tick, so only the per-record stamps order them.
void fix_clock(PresetMetadataStore& store) {
    store.set_clock([] { return std::int64_t{1000}; });
}

bool has(const std::vector<std::string>& v, const std::string& s) {
    return std::find(v.begin(), v.end(), s) != v.end();
}

FRAMEWORK_TEST(a_cleared_program_map_stays_cleared_across_instances) {
    TempDir dir;
    PresetMetadataStore a(dir.file()), b(dir.file());
    fix_clock(a);
    fix_clock(b);
    CHECK(a.set_program_map_json("{\"x\": 1}"));
    CHECK(b.load());
    CHECK(!b.program_map_json().empty());
    CHECK(a.set_program_map_json(""));
    b.reload_if_changed();
    CHECK(b.program_map_json().empty());
    // An unrelated edit by the instance that saw the clear must not bring the map back.
    CHECK(b.set_favourite("k", true, ""));
    a.reload_if_changed();
    CHECK(a.program_map_json().empty());
    PresetMetadataStore c(dir.file());
    CHECK(c.load());
    CHECK(c.program_map_json().empty());
}

FRAMEWORK_TEST(an_edit_after_erase_starts_from_a_blank_record) {
    TempDir dir;
    PresetMetadataStore s(dir.file());
    fix_clock(s);
    CHECK(s.set_favourite("k", true, "d1"));
    CHECK(s.set_display_name("k", "Name", ""));
    CHECK(s.erase("k"));
    CHECK(s.find("k") == nullptr);
    CHECK(s.add_tag("k", "bright", ""));
    const auto* r = s.find("k");
    CHECK(r != nullptr);
    if (r) {
        CHECK(!r->favourite);
        CHECK(r->display_name.empty());
        CHECK(r->digest.empty());
        CHECK(r->tags_add.size() == 1);
    }
}

FRAMEWORK_TEST(an_edit_after_rekey_leaves_the_old_key_blank) {
    TempDir dir;
    PresetMetadataStore s(dir.file());
    fix_clock(s);
    CHECK(s.set_favourite("old", true, ""));
    CHECK(s.set_display_name("old", "Name", ""));
    CHECK(s.rekey("old", "new"));
    CHECK(s.find("old") == nullptr);
    CHECK(s.add_tag("old", "t", ""));
    const auto* old_record = s.find("old");
    CHECK(old_record != nullptr);
    if (old_record) {
        CHECK(!old_record->favourite);
        CHECK(old_record->display_name.empty());
    }
    const auto* moved = s.find("new");
    CHECK(moved != nullptr);
    if (moved) {
        CHECK(moved->favourite);
        CHECK(moved->display_name == "Name");
    }
}

FRAMEWORK_TEST(erase_and_rekey_see_a_record_another_instance_created) {
    TempDir dir;
    PresetMetadataStore a(dir.file()), b(dir.file());
    fix_clock(a);
    fix_clock(b);
    CHECK(b.load());
    CHECK(a.set_favourite("gone", true, ""));
    CHECK(a.set_favourite("moved", true, ""));
    CHECK(b.find("gone") == nullptr); // b has not seen either yet
    CHECK(b.erase("gone"));
    CHECK(b.rekey("moved", "elsewhere"));
    CHECK(b.find("gone") == nullptr);
    CHECK(b.find("moved") == nullptr);
    CHECK(b.find("elsewhere") != nullptr);
    a.reload_if_changed();
    CHECK(a.find("gone") == nullptr);
    CHECK(a.find("elsewhere") != nullptr);
    // A record that exists nowhere is still reported missing.
    CHECK(!b.erase("never"));
    CHECK(!b.rekey("never", "other"));
    CHECK(b.find("never") == nullptr);
}

FRAMEWORK_TEST(a_tag_taken_from_find_survives_the_edit_that_moves_it) {
    TempDir dir;
    PresetMetadataStore s(dir.file());
    fix_clock(s);
    CHECK(s.add_tag("k", "Warm", ""));
    const auto* r = s.find("k");
    CHECK(r != nullptr && r->tags_add.size() == 1);
    if (!r || r->tags_add.size() != 1)
        return;
    CHECK(s.remove_tag("k", r->tags_add[0], "")); // the argument is erased by the edit
    r = s.find("k");
    CHECK(r != nullptr);
    if (!r)
        return;
    CHECK(r->tags_add.empty());
    CHECK(r->tags_remove.size() == 1 && has(r->tags_remove, "Warm"));
    CHECK(s.add_tag("k", r->tags_remove[0], ""));
    r = s.find("k");
    CHECK(r != nullptr);
    if (!r)
        return;
    CHECK(r->tags_remove.empty());
    CHECK(r->tags_add.size() == 1 && has(r->tags_add, "Warm"));
}

} // namespace

int main() { return framework_test::run_all(); }
