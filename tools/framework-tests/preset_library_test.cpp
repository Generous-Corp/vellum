// timing-stress-exempt: the clock only makes a unique temporary directory name.
// The preset library over a real PresetManager, PresetMetadataStore and
// ProgramMap: indexing and search, edits that persist across instances,
// re-linking a renamed preset by its digest, orphan cleanup, and the program
// map. Presets live in a temporary factory folder; the user folder is a
// plug-in name no machine has, so nothing outside the temporary folder is read
// or written.

#include "framework_test.hpp"

#include <vellum/state/preset_library.hpp>
#include <vellum/state/preset_manager.hpp>
#include <vellum/state/store.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>

namespace {

using namespace vellum::state;
namespace fs = std::filesystem;

struct TempDir {
    fs::path path;
    TempDir() {
        static std::atomic<int> counter{0};
        path = fs::temp_directory_path() /
               ("vellum-preset-library-" +
                std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) + "-" +
                std::to_string(counter++));
        fs::create_directories(path / "factory");
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
    fs::path factory() const { return path / "factory"; }
    fs::path overlay() const { return path / "overlay" / "library.json"; }
};

void write_preset(const fs::path& file, double a, double b) {
    fs::create_directories(file.parent_path());
    std::ofstream out(file, std::ios::binary | std::ios::trunc);
    out << "{\"parameters\": {\"cutoff\": " << a << ", \"gain\": " << b << "}}";
}

// A manager over `dir`'s factory folder. The plug-in name is unique to the
// test so the (empty) user folder never matches a real install.
struct Fixture {
    TempDir dir;
    StateStore store;
    PresetManager manager{store, "VellumTest", "preset-library-test-no-such-plugin"};
    Fixture() { manager.set_factory_presets_dir(dir.factory()); }
};

bool has(const std::vector<std::string>& v, const std::string& s) {
    return std::find(v.begin(), v.end(), s) != v.end();
}

std::vector<std::string> names(const PresetPage& page) {
    std::vector<std::string> out;
    for (const auto& i : page.items)
        out.push_back(i.name);
    return out;
}

FRAMEWORK_TEST(indexes_every_preset_under_a_stable_key_and_searches_them) {
    Fixture f;
    write_preset(f.dir.factory() / "Warm Pad.json", 0.1, 0.2);
    write_preset(f.dir.factory() / "Keys" / "Bright Bell.json", 0.3, 0.4);
    write_preset(f.dir.factory() / "Bass.json", 0.5, 0.6);
    PresetLibrary lib(f.manager, {});

    const auto all = lib.query({});
    CHECK(all.total == 3);
    CHECK(names(all) == (std::vector<std::string>{"Bass", "Bright Bell", "Warm Pad"}));
    CHECK(lib.find("factory:Warm Pad").has_value());
    CHECK(lib.find("factory:Keys/Bright Bell").has_value());
    CHECK(lib.key_for(f.dir.factory() / "Bass.json") == "factory:Bass");
    CHECK(make_preset_key(PresetSource::content, "x/y", "pack") == "content:pack:x/y");
    CHECK(lib.find("factory:Keys/Bright Bell")->folder == "Keys");

    PresetQuery q;
    q.text = "bell";
    CHECK(names(lib.query(q)) == (std::vector<std::string>{"Bright Bell"}));
    q.text = "keys"; // a folder match
    CHECK(names(lib.query(q)) == (std::vector<std::string>{"Bright Bell"}));
    q.text = "pad warm"; // every word, any order
    CHECK(lib.query(q).total == 1);
    q.text = "pad bell"; // no preset has both
    CHECK(lib.query(q).total == 0);

    PresetQuery page;
    page.offset = 1;
    page.limit = 1;
    const auto second = lib.query(page);
    CHECK(second.total == 3);
    CHECK(names(second) == (std::vector<std::string>{"Bright Bell"}));
    page.offset = 10;
    CHECK(lib.query(page).items.empty());
}

FRAMEWORK_TEST(overlay_path_keeps_dot_components_inside_app_data) {
    const auto root = PresetLibrary::default_overlay_path("TestCo", "LibPlugin")
                          .parent_path()
                          .parent_path()
                          .parent_path()
                          .parent_path();
    CHECK(!root.empty());
    const std::pair<const char*, const char*> hostile[] = {
        {"..", "LibPlugin"}, {"TestCo", ".."}, {"..", ".."}, {".", "."}, {"", ""}};
    for (const auto& [manufacturer, plugin] : hostile) {
        const auto path = PresetLibrary::default_overlay_path(manufacturer, plugin).lexically_normal();
        const auto relative = path.lexically_relative(root.lexically_normal());
        CHECK(!relative.empty());
        CHECK(*relative.begin() != "..");
        CHECK(path.filename() == "library.json");
        CHECK(std::distance(relative.begin(), relative.end()) == 4);
    }
}

FRAMEWORK_TEST(the_digest_follows_parameter_values_not_file_layout) {
    TempDir dir;
    write_preset(dir.path / "a.json", 0.25, 0.75);
    {
        std::ofstream out(dir.path / "b.json", std::ios::binary);
        out << "{ \"name\": \"renamed\",\n \"parameters\": {\"gain\": 0.75, \"cutoff\": 0.25} }";
    }
    write_preset(dir.path / "c.json", 0.25, 0.5);
    const auto a = preset_digest(dir.path / "a.json");
    CHECK(a.rfind("sha256:", 0) == 0);
    CHECK(a == preset_digest(dir.path / "b.json"));
    CHECK(a != preset_digest(dir.path / "c.json"));
    CHECK(preset_digest(dir.path / "missing.json").empty());
    {
        std::ofstream out(dir.path / "raw.json", std::ios::binary);
        out << "not json at all";
    }
    CHECK(preset_digest(dir.path / "raw.json").rfind("raw:", 0) == 0);
}

FRAMEWORK_TEST(edits_apply_to_the_summary_and_persist_across_instances) {
    Fixture f;
    write_preset(f.dir.factory() / "Lead.json", 0.1, 0.2);
    write_preset(f.dir.factory() / "Pad.json", 0.3, 0.4);
    {
        PresetLibrary lib(f.manager, f.dir.overlay());
        CHECK(lib.capabilities().persistence);
        const auto before = lib.generation();
        CHECK(lib.set_favourite("factory:Lead", true));
        CHECK(lib.add_tag("factory:Lead", "Warm"));
        lib.add_tag("factory:Lead", "warm"); // already present, any case
        CHECK(lib.set_display_name("factory:Lead", "Hero Lead"));
        CHECK(lib.generation() > before);
        CHECK(!lib.set_favourite("factory:Nope", true));

        const auto lead = lib.find("factory:Lead");
        CHECK(lead.has_value());
        CHECK(lead->favourite);
        CHECK(lead->display_name == "Hero Lead");
        CHECK(lead->name == "Lead");
        CHECK(has(lead->tags, "Warm"));
        CHECK(lead->tags.size() == 1);

        PresetQuery fav;
        fav.favourite = true;
        CHECK(names(lib.query(fav)) == (std::vector<std::string>{"Lead"}));
        PresetQuery tagged;
        tagged.tags_all = {"WARM"};
        CHECK(lib.query(tagged).total == 1);
        PresetQuery by_override;
        by_override.text = "hero";
        CHECK(lib.query(by_override).total == 1);

        CHECK(lib.remove_tag("factory:Lead", "warm"));
        CHECK(lib.find("factory:Lead")->tags.empty());
    }
    // A fresh library over the same overlay file sees what the first wrote.
    PresetLibrary again(f.manager, f.dir.overlay());
    const auto lead = again.find("factory:Lead");
    CHECK(lead.has_value());
    CHECK(lead->favourite);
    CHECK(lead->display_name == "Hero Lead");
    CHECK(!again.find("factory:Pad")->favourite);
    // An empty name clears the override.
    CHECK(again.set_display_name("factory:Lead", ""));
    CHECK(again.find("factory:Lead")->display_name == "Lead");
}

FRAMEWORK_TEST(without_an_overlay_file_edits_last_for_the_session_only) {
    Fixture f;
    write_preset(f.dir.factory() / "Lead.json", 0.1, 0.2);
    PresetLibrary lib(f.manager, {});
    CHECK(!lib.capabilities().persistence);
    CHECK(lib.set_favourite("factory:Lead", true));
    CHECK(lib.find("factory:Lead")->favourite);
}

FRAMEWORK_TEST(a_renamed_preset_keeps_its_edits_by_digest) {
    Fixture f;
    write_preset(f.dir.factory() / "Old Name.json", 0.1, 0.2);
    write_preset(f.dir.factory() / "Other.json", 0.7, 0.8);
    PresetLibrary lib(f.manager, f.dir.overlay());
    CHECK(lib.set_favourite("factory:Old Name", true));
    CHECK(lib.add_tag("factory:Old Name", "Keep"));
    CHECK(lib.set_favourite("factory:Other", true));

    fs::rename(f.dir.factory() / "Old Name.json", f.dir.factory() / "New Name.json");
    lib.refresh();

    CHECK(!lib.find("factory:Old Name").has_value());
    const auto moved = lib.find("factory:New Name");
    CHECK(moved.has_value());
    CHECK(moved->favourite);
    CHECK(has(moved->tags, "Keep"));
    CHECK(lib.orphan_count() == 0);
    CHECK(lib.find("factory:Other")->favourite);

    // The re-link was written, so a new instance finds the edits at the new key.
    PresetLibrary again(f.manager, f.dir.overlay());
    CHECK(again.find("factory:New Name")->favourite);
    CHECK(again.orphan_count() == 0);
}

FRAMEWORK_TEST(a_changed_preset_is_not_relinked_and_its_edits_become_orphans) {
    Fixture f;
    write_preset(f.dir.factory() / "Lead.json", 0.1, 0.2);
    PresetLibrary lib(f.manager, f.dir.overlay());
    CHECK(lib.set_favourite("factory:Lead", true));

    fs::remove(f.dir.factory() / "Lead.json");
    write_preset(f.dir.factory() / "Different.json", 0.9, 0.9); // other digest
    lib.refresh();

    CHECK(lib.orphan_count() == 1);
    CHECK(!lib.find("factory:Different")->favourite);

    // The edits are kept: the preset returning brings them back.
    write_preset(f.dir.factory() / "Lead.json", 0.1, 0.2);
    lib.refresh();
    CHECK(lib.orphan_count() == 0);
    CHECK(lib.find("factory:Lead")->favourite);
}

FRAMEWORK_TEST(clear_orphans_erases_every_orphan_and_keeps_live_edits) {
    Fixture f;
    for (int i = 0; i < 4; ++i)
        write_preset(f.dir.factory() / ("P" + std::to_string(i) + ".json"), 0.1 * (i + 1), 0.5);
    write_preset(f.dir.factory() / "Live.json", 0.95, 0.05);
    PresetLibrary lib(f.manager, f.dir.overlay());
    for (int i = 0; i < 4; ++i)
        CHECK(lib.set_favourite("factory:P" + std::to_string(i), true));
    CHECK(lib.set_favourite("factory:Live", true));

    for (int i = 0; i < 4; ++i)
        fs::remove(f.dir.factory() / ("P" + std::to_string(i) + ".json"));
    lib.refresh();
    CHECK(lib.orphan_count() == 4);

    int changed = 0;
    lib.on_changed = [&] { ++changed; };
    lib.clear_orphans();
    CHECK(lib.orphan_count() == 0);
    CHECK(changed >= 1);
    CHECK(lib.find("factory:Live")->favourite);

    // Gone for good: a fresh instance has no orphans either.
    PresetLibrary again(f.manager, f.dir.overlay());
    CHECK(again.orphan_count() == 0);
    CHECK(again.find("factory:Live")->favourite);
}

FRAMEWORK_TEST(the_program_map_is_off_until_enabled_then_pins_every_preset) {
    Fixture f;
    write_preset(f.dir.factory() / "A.json", 0.1, 0.1);
    write_preset(f.dir.factory() / "B.json", 0.2, 0.2);
    write_preset(f.dir.factory() / "C.json", 0.3, 0.3);
    PresetLibrary lib(f.manager, f.dir.overlay());

    CHECK(!lib.program_map_enabled());
    CHECK(!lib.capabilities().program_map);
    CHECK(!lib.program_of("factory:A").has_value());

    lib.enable_program_map();
    CHECK(lib.program_map_enabled());
    CHECK(lib.capabilities().program_map);
    // Factory presets sit in bank 0, in name order.
    const auto a = lib.program_of("factory:A");
    const auto b = lib.program_of("factory:B");
    const auto c = lib.program_of("factory:C");
    CHECK(a.has_value() && b.has_value() && c.has_value());
    CHECK(a->bank == 0 && b->bank == 0 && c->bank == 0);
    CHECK(!(*a == *b) && !(*b == *c));
    CHECK(lib.preset_at(*b)->key == "factory:B");
    CHECK(lib.find("factory:B")->program == b);

    PresetQuery in_bank;
    in_bank.bank = 0;
    in_bank.sort = PresetSort::program;
    CHECK(lib.query(in_bank).total == 3);
    in_bank.bank = 9;
    CHECK(lib.query(in_bank).total == 0);

    // A preset added later gets a new slot; the others never move.
    write_preset(f.dir.factory() / "AA.json", 0.4, 0.4);
    lib.refresh();
    CHECK(lib.program_of("factory:A") == a);
    CHECK(lib.program_of("factory:B") == b);
    CHECK(lib.program_of("factory:C") == c);
    CHECK(lib.program_of("factory:AA").has_value());

    // The assignments were saved with the edits.
    PresetLibrary again(f.manager, f.dir.overlay());
    CHECK(again.program_of("factory:B") == b);
    CHECK(again.preset_at(*c)->key == "factory:C");
}

FRAMEWORK_TEST(assign_clear_and_renumber_move_presets_between_slots) {
    Fixture f;
    write_preset(f.dir.factory() / "A.json", 0.1, 0.1);
    write_preset(f.dir.factory() / "B.json", 0.2, 0.2);
    PresetLibrary lib(f.manager, f.dir.overlay());
    lib.enable_program_map();

    const BankProgram spot{3, 7};
    CHECK(lib.assign_program(spot, "factory:A"));
    CHECK(lib.program_of("factory:A") == spot);
    CHECK(lib.preset_at(spot)->key == "factory:A");
    CHECK(!lib.assign_program({3, 8}, "factory:Missing"));

    // Assigning B to A's slot moves B there, and A loses it.
    CHECK(lib.assign_program(spot, "factory:B"));
    CHECK(lib.program_of("factory:B") == spot);
    CHECK(lib.preset_at(spot)->key == "factory:B");

    CHECK(lib.set_bank_name(3, "Leads"));
    CHECK(lib.program_map().find_bank(3) != nullptr);
    CHECK(lib.program_map().find_bank(3)->name == "Leads");
    CHECK(lib.renumber_bank(3, 5));
    CHECK(lib.program_of("factory:B") == (BankProgram{5, 7}));
    CHECK(!lib.preset_at(spot).has_value());

    CHECK(lib.clear_program({5, 7}));
    CHECK(!lib.program_of("factory:B").has_value());
    CHECK(!lib.clear_program({5, 7})); // already empty
}

FRAMEWORK_TEST(a_renamed_preset_keeps_its_program_slot) {
    Fixture f;
    write_preset(f.dir.factory() / "Lead.json", 0.1, 0.2);
    write_preset(f.dir.factory() / "Pad.json", 0.3, 0.4);
    PresetLibrary lib(f.manager, f.dir.overlay());
    lib.enable_program_map();
    CHECK(lib.set_favourite("factory:Lead", true)); // records the digest
    CHECK(lib.assign_program({2, 4}, "factory:Lead"));

    fs::rename(f.dir.factory() / "Lead.json", f.dir.factory() / "Hero.json");
    lib.refresh();

    CHECK(lib.program_of("factory:Hero") == (BankProgram{2, 4}));
    CHECK(lib.preset_at({2, 4})->key == "factory:Hero");
    CHECK(lib.orphan_count() == 0);
}

FRAMEWORK_TEST(on_changed_runs_after_an_edit_and_after_a_refresh) {
    Fixture f;
    write_preset(f.dir.factory() / "Lead.json", 0.1, 0.2);
    PresetLibrary lib(f.manager, {});
    int changed = 0;
    lib.on_changed = [&] { ++changed; };
    CHECK(lib.set_favourite("factory:Lead", true));
    CHECK(changed == 1);
    lib.set_favourite("factory:Missing", true); // a failed edit does not notify
    CHECK(changed == 1);
    lib.refresh();
    CHECK(changed == 2);
}

} // namespace

int main() { return framework_test::run_all(); }
