// The offscreen switch for windows created by a test: VELLUM_TEST_OFFSCREEN
// turns it on, VELLUM_TEST_SHOW_WINDOWS overrides it, and ctest sets the switch
// for every registered test.
#include "framework_test.hpp"

#include <vellum/platform/test_visibility.hpp>

#include <cstdlib>

namespace {

// POSIX setenv/unsetenv do not exist on Windows; _putenv_s with an empty value
// removes the variable there.
void set_env(const char* name, const char* value) {
#if defined(_WIN32)
    ::_putenv_s(name, value ? value : "");
#else
    if (value)
        ::setenv(name, value, 1);
    else
        ::unsetenv(name);
#endif
}

FRAMEWORK_TEST(ctest_sets_the_offscreen_switch_for_this_test) {
    // Registered through CMake, so the property is already in the environment.
    if (const char* shown = std::getenv("VELLUM_TEST_SHOW_WINDOWS"); shown && *shown) {
        framework_test::skip_case("a person asked for visible windows");
        return;
    }
    CHECK(vellum::platform::test_windows_offscreen());
}

FRAMEWORK_TEST(the_switch_follows_the_environment) {
    set_env("VELLUM_TEST_SHOW_WINDOWS", nullptr);
    set_env("VELLUM_TEST_OFFSCREEN", nullptr);
    CHECK(!vellum::platform::test_windows_offscreen());
    for (const char* on : {"1", "yes", "true", "on", "anything"}) {
        set_env("VELLUM_TEST_OFFSCREEN", on);
        CHECK(vellum::platform::test_windows_offscreen());
    }
    for (const char* off : {"", "0", "false", "off", "no"}) {
        set_env("VELLUM_TEST_OFFSCREEN", off);
        CHECK(!vellum::platform::test_windows_offscreen());
    }
}

FRAMEWORK_TEST(show_windows_overrides_offscreen) {
    set_env("VELLUM_TEST_OFFSCREEN", "1");
    set_env("VELLUM_TEST_SHOW_WINDOWS", "1");
    CHECK(!vellum::platform::test_windows_offscreen());
    set_env("VELLUM_TEST_SHOW_WINDOWS", "0");
    CHECK(vellum::platform::test_windows_offscreen());
}

} // namespace

int main() {
    return framework_test::run_all();
}
