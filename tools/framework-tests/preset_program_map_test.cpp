// Faithful port of the ProgramMap cases of Pulp's test/test_preset_program_map.cpp
// (the pure-data cases; the PresetLibrary/PresetManager cases are not part of
// this port). The renumber no-op case is deliberately absent: renumbering a bank
// to its own number is rejected upstream, tracked in
// https://github.com/Generous-Corp/pulp/issues/13742, and this port follows Pulp.
#include "catch_shim.hpp"

#include <vellum/state/preset_program_map.hpp>

#include <string>

using namespace vellum::state;

TEST_CASE("bank numbers are 14-bit and positions order by bank then program",
          "[state][preset][program]") {
    REQUIRE(make_bank(0, 0) == 0);
    REQUIRE(make_bank(1, 2) == 130);
    REQUIRE(make_bank(127, 127) == kMaxProgramBank);
    REQUIRE(make_bank(0xFF, 0xFF) == kMaxProgramBank); // high bits masked
    REQUIRE(BankProgram{1, 5} < BankProgram{2, 0});
    REQUIRE(BankProgram{1, 5} < BankProgram{1, 6});
}

TEST_CASE("assign moves a preset between slots and clear empties one", "[state][preset][program]") {
    ProgramMap map;
    REQUIRE(map.assign({0, 3}, "factory:A"));
    REQUIRE(map.key_at({0, 3}) == "factory:A");
    REQUIRE(map.position_of("factory:A") == BankProgram{0, 3});

    REQUIRE(map.assign({2, 9}, "factory:A")); // moves, does not duplicate
    REQUIRE_FALSE(map.key_at({0, 3}).has_value());
    REQUIRE(map.position_of("factory:A") == BankProgram{2, 9});

    REQUIRE(map.assign({2, 9}, "factory:B")); // replaces the occupant
    REQUIRE_FALSE(map.position_of("factory:A").has_value());

    REQUIRE(map.clear({2, 9}));
    REQUIRE_FALSE(map.clear({2, 9}));
    REQUIRE_FALSE(map.assign({kMaxProgramBank + 1, 0}, "x"));
    REQUIRE_FALSE(map.assign({0, 128}, "x"));
    REQUIRE_FALSE(map.assign({0, 0}, ""));
}

TEST_CASE("banks can be named and renumbered but not onto an existing number",
          "[state][preset][program]") {
    ProgramMap map;
    map.assign({4, 0}, "k1");
    map.assign({9, 0}, "k2");
    REQUIRE(map.set_bank_name(4, "Leads"));
    REQUIRE_FALSE(map.set_bank_name(5, "Nope"));
    REQUIRE(map.renumber_bank(4, 20));
    REQUIRE(map.position_of("k1") == BankProgram{20, 0});
    REQUIRE(map.find_bank(20)->name == "Leads");
    REQUIRE_FALSE(map.renumber_bank(20, 9)); // taken
    REQUIRE_FALSE(map.renumber_bank(20, kMaxProgramBank + 1));
    REQUIRE_FALSE(map.renumber_bank(3, 7));   // no such bank
    REQUIRE(map.banks().front().number == 9); // kept sorted
}

TEST_CASE("pinning gives new keys free slots and never moves existing ones",
          "[state][preset][program]") {
    ProgramMap map;
    ProgramPinGroup factory{"factory:", "Factory", {"factory:A", "factory:B", "factory:C"}};
    REQUIRE(map.pin_defaults({factory}));
    REQUIRE(map.position_of("factory:A") == BankProgram{0, 0});
    REQUIRE(map.position_of("factory:C") == BankProgram{0, 2});
    REQUIRE_FALSE(map.pin_defaults({factory})); // idempotent

    // An update adds a preset that sorts first and removes nothing: the
    // existing numbers do not shift; the newcomer takes the next free slot.
    ProgramPinGroup updated{
        "factory:", "Factory", {"factory:0New", "factory:A", "factory:B", "factory:C"}};
    REQUIRE(map.pin_defaults({updated}));
    REQUIRE(map.position_of("factory:A") == BankProgram{0, 0});
    REQUIRE(map.position_of("factory:0New") == BankProgram{0, 3});

    // A preset that disappears leaves its slot empty; the next newcomer fills
    // the gap rather than renumbering the others.
    ProgramPinGroup shrunk{"factory:", "Factory", {"factory:A", "factory:C", "factory:Z"}};
    map.clear({0, 1});
    REQUIRE(map.pin_defaults({shrunk}));
    REQUIRE(map.position_of("factory:Z") == BankProgram{0, 1});
    REQUIRE(map.position_of("factory:C") == BankProgram{0, 2});
}

TEST_CASE("sources get their own banks: factory 0, user 1, packs next free",
          "[state][preset][program]") {
    ProgramMap map;
    // The user source is seen first, but bank numbers belong to the source.
    REQUIRE(map.pin_defaults({{"user:", "User", {"user:U"}},
                              {"factory:", "Factory", {"factory:F"}},
                              {"content:expansion:", "expansion", {"content:expansion:X"}}}));
    REQUIRE(map.position_of("factory:F") == BankProgram{0, 0});
    REQUIRE(map.position_of("user:U") == BankProgram{1, 0});
    REQUIRE(map.position_of("content:expansion:X") == BankProgram{2, 0});
    REQUIRE(map.find_bank(2)->name == "expansion");
}

TEST_CASE("a source with more than 128 presets spills into a further bank",
          "[state][preset][program]") {
    ProgramMap map;
    ProgramPinGroup group{"factory:", "Factory", {}};
    for (int i = 0; i < 130; ++i)
        group.keys.push_back("factory:p" + std::to_string(1000 + i));
    REQUIRE(map.pin_defaults({group}));
    REQUIRE(map.position_of("factory:p1000") == BankProgram{0, 0});
    REQUIRE(map.position_of("factory:p1127") == BankProgram{0, 127});
    REQUIRE(map.position_of("factory:p1128") == BankProgram{2, 0}); // bank 1 is the user bank's
    REQUIRE(map.find_bank(2)->scope == "factory:");

    // A later newcomer from the same source fills the first free slot of its
    // banks. The preset whose slot was cleared stays unassigned: a key is
    // pinned once.
    map.clear({0, 5});
    group.keys.push_back("factory:late");
    REQUIRE(map.pin_defaults({group}));
    REQUIRE(map.position_of("factory:late") == BankProgram{0, 5});
    REQUIRE_FALSE(map.position_of("factory:p1005").has_value());
}

TEST_CASE("a cleared slot is not refilled by a later pin, and a rekey carries the slot",
          "[state][preset][program]") {
    ProgramMap map;
    ProgramPinGroup group{"factory:", "Factory", {"factory:A", "factory:B"}};
    map.pin_defaults({group});
    REQUIRE(map.clear({0, 0}));
    REQUIRE_FALSE(map.pin_defaults({group})); // A was seen: nothing to do
    REQUIRE_FALSE(map.position_of("factory:A").has_value());
    // Assigning it by hand works as ever.
    REQUIRE(map.assign({4, 4}, "factory:A"));

    REQUIRE(map.rekey("factory:B", "factory:B2"));
    REQUIRE(map.position_of("factory:B2") == BankProgram{0, 1});
    REQUIRE_FALSE(map.position_of("factory:B").has_value());
    // The new name is a seen key too: pinning does not hand it a second slot.
    ProgramPinGroup renamed{"factory:", "Factory", {"factory:A", "factory:B2"}};
    REQUIRE_FALSE(map.pin_defaults({renamed}));
    REQUIRE_FALSE(map.rekey("factory:nope", "factory:x"));
    REQUIRE_FALSE(map.rekey("factory:B2", "factory:A")); // target already has a slot
}

TEST_CASE("the map round-trips through JSON and refuses damaged documents",
          "[state][preset][program]") {
    ProgramMap map;
    map.pin_defaults({{"factory:", "Fac\"tory", {"factory:A", "factory:B"}}});
    map.assign({300, 127}, "user:Mine");
    map.set_bank_name(300, "Mine");

    auto again = ProgramMap::from_json(map.to_json());
    REQUIRE(again.has_value());
    REQUIRE(*again == map);
    REQUIRE(again->find_bank(0)->name == "Fac\"tory");

    REQUIRE_FALSE(ProgramMap::from_json("not json").has_value());
    REQUIRE_FALSE(ProgramMap::from_json("{}").has_value());
    REQUIRE_FALSE(ProgramMap::from_json(R"({"banks":[{"number":99999,"slots":{}}]})").has_value());
    REQUIRE_FALSE(
        ProgramMap::from_json(R"({"banks":[{"number":0,"slots":{"200":"k"}}]})").has_value());
    REQUIRE_FALSE(
        ProgramMap::from_json(R"({"banks":[{"number":0,"slots":{"x":"k"}}]})").has_value());
    // One key in two slots would make the position ambiguous.
    REQUIRE_FALSE(
        ProgramMap::from_json(R"({"banks":[{"number":0,"slots":{"0":"k","1":"k"}}]})").has_value());
    // Two banks with the same number.
    REQUIRE_FALSE(
        ProgramMap::from_json(R"({"banks":[{"number":0,"slots":{}},{"number":0,"slots":{}}]})")
            .has_value());
}

int main() { return framework_test::run_all(); }
