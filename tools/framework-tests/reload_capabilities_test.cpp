// Capability model for the scripted-UI bridge, ported from Pulp's
// test/test_reload_capabilities.cpp (name round trip, empty default, all(),
// fail-closed parse), plus the Vellum cases for what a failed parse leaves in
// its output, the legacy-default flag and first_effectful.
#include "catch_shim.hpp"

#include <vellum/runtime/reload_capabilities.hpp>

#include <string>
#include <vector>

using vellum::runtime::CapabilitySet;
using vellum::runtime::ReloadCapability;
using vellum::runtime::capability_from_name;
using vellum::runtime::capability_name;

TEST_CASE("capability names round-trip", "[reload][capabilities]") {
    for (auto c : {ReloadCapability::Exec, ReloadCapability::Clipboard,
                   ReloadCapability::Filesystem, ReloadCapability::Storage,
                   ReloadCapability::Ai, ReloadCapability::RuntimeImport,
                   ReloadCapability::Network}) {
        ReloadCapability parsed;
        REQUIRE(capability_from_name(capability_name(c), parsed));
        REQUIRE(parsed == c);
    }
}

TEST_CASE("default CapabilitySet is empty (consumer-default = most restrictive)",
          "[reload][capabilities]") {
    CapabilitySet s;
    REQUIRE(s.empty());
    REQUIRE_FALSE(s.has(ReloadCapability::Filesystem));
    REQUIRE_FALSE(s.has(ReloadCapability::Exec));
}

TEST_CASE("all() grants every capability (dev-unenforced posture)",
          "[reload][capabilities]") {
    auto s = CapabilitySet::all();
    REQUIRE_FALSE(s.empty());
    REQUIRE(s.has(ReloadCapability::Exec));
    REQUIRE(s.has(ReloadCapability::Filesystem));
    REQUIRE(s.has(ReloadCapability::RuntimeImport));
    REQUIRE(s.has(ReloadCapability::Network));
}

TEST_CASE("parse builds the declared set; unknown token fails closed",
          "[reload][capabilities]") {
    CapabilitySet s;
    REQUIRE(CapabilitySet::parse({"filesystem", "storage"}, s));
    REQUIRE(s.has(ReloadCapability::Filesystem));
    REQUIRE(s.has(ReloadCapability::Storage));
    REQUIRE_FALSE(s.has(ReloadCapability::Network));

    // An unrecognized capability rejects the WHOLE set (never silently drop it).
    CapabilitySet bad;
    REQUIRE_FALSE(CapabilitySet::parse({"filesystem", "teleport"}, bad));
    REQUIRE(bad.empty());  // untouched → still most-restrictive
}

TEST_CASE("a failed parse leaves no grant from the set the caller reused",
          "[reload][capabilities]") {
    CapabilitySet reused = CapabilitySet::all();
    REQUIRE_FALSE(CapabilitySet::parse({"filesystem", "teleport"}, reused));
    REQUIRE(reused.empty());
    REQUIRE_FALSE(reused.is_legacy_default());

    CapabilitySet granted;
    granted.grant(ReloadCapability::Exec);
    REQUIRE_FALSE(CapabilitySet::parse({"teleport"}, granted));
    REQUIRE_FALSE(granted.has(ReloadCapability::Exec));
}

TEST_CASE("an explicit grant replaces the legacy default; parse never yields it",
          "[reload][capabilities]") {
    CapabilitySet all = CapabilitySet::all();
    REQUIRE(all.is_legacy_default());
    all.grant(ReloadCapability::Exec);
    REQUIRE_FALSE(all.is_legacy_default());

    CapabilitySet parsed;
    REQUIRE(CapabilitySet::parse({"exec"}, parsed));
    REQUIRE_FALSE(parsed.is_legacy_default());
}

TEST_CASE("first_effectful returns the first granted capability in declaration order",
          "[reload][capabilities]") {
    CapabilitySet s;
    REQUIRE_FALSE(s.first_effectful().has_value());
    s.grant(ReloadCapability::Network);
    REQUIRE(s.first_effectful() == ReloadCapability::Network);
    s.grant(ReloadCapability::Storage);
    REQUIRE(s.first_effectful() == ReloadCapability::Storage);
    s.grant(ReloadCapability::Exec);
    REQUIRE(s.first_effectful() == ReloadCapability::Exec);
}

int main() {
    return framework_test::run_all();
}
