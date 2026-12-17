// The plug-in instance hook registry: hooks run in registration order with the
// bundle identifier, a repeat registration is one entry, a null hook and a full
// table are refused, and notifying with no hook is harmless.
#include "catch_shim.hpp"

#include <vellum/runtime/plugin_instance_hooks.hpp>

#include "plugin_instance_hook_table.hpp"

#include <string>
#include <string_view>
#include <vector>

using namespace vellum::runtime;

namespace {
std::vector<std::string>& log() {
    static std::vector<std::string> entries;
    return entries;
}
void hook_a(std::string_view id) noexcept { log().push_back("a:" + std::string(id)); }
void hook_b(std::string_view id) noexcept { log().push_back("b:" + std::string(id)); }
void hook_c(std::string_view id) noexcept { log().push_back("c:" + std::string(id)); }
void many_0(std::string_view) noexcept {}
void many_1(std::string_view) noexcept {}
void many_2(std::string_view) noexcept {}
void many_3(std::string_view) noexcept {}
void many_4(std::string_view) noexcept {}
void many_5(std::string_view) noexcept {}
void many_6(std::string_view) noexcept {}
void many_7(std::string_view) noexcept {}
} // namespace

TEST_CASE("hooks run in registration order with the bundle id", "[plugin-instance-hooks]") {
    detail::PluginInstanceHookTable table;
    log().clear();
    REQUIRE(table.add(&hook_b));
    REQUIRE(table.add(&hook_a));
    table.notify("com.example.plugin");
    REQUIRE(log() == std::vector<std::string>{"b:com.example.plugin", "a:com.example.plugin"});
}

TEST_CASE("a repeated hook is one entry and a null hook is refused", "[plugin-instance-hooks]") {
    detail::PluginInstanceHookTable table;
    log().clear();
    REQUIRE(table.add(&hook_a));
    REQUIRE(table.add(&hook_a));
    REQUIRE_FALSE(table.add(nullptr));
    table.notify("x");
    REQUIRE(log() == std::vector<std::string>{"a:x"});
}

TEST_CASE("a full table refuses another hook but keeps the ones it has",
          "[plugin-instance-hooks]") {
    detail::PluginInstanceHookTable table;
    const PluginInstanceHook all[] = {&many_0, &many_1, &many_2, &many_3,
                                      &many_4, &many_5, &many_6, &many_7};
    static_assert(sizeof(all) / sizeof(all[0]) == kMaxPluginInstanceHooks);
    for (const auto hook : all)
        REQUIRE(table.add(hook));
    REQUIRE_FALSE(table.add(&hook_c));
    REQUIRE(table.add(&many_3)); // already present: still accepted
    log().clear();
    table.notify("x");
    REQUIRE(log().empty()); // hook_c was refused, never ran
}

TEST_CASE("notifying with no hook registered is harmless", "[plugin-instance-hooks]") {
    detail::PluginInstanceHookTable table;
    table.notify("anything");
    REQUIRE(true);
}

TEST_CASE("the process table runs a registered hook", "[plugin-instance-hooks]") {
    log().clear();
    REQUIRE(add_plugin_instance_hook(&hook_c));
    notify_plugin_instance_created("com.example.process");
    REQUIRE(log() == std::vector<std::string>{"c:com.example.process"});
}

int main() {
    return framework_test::run_all();
}
