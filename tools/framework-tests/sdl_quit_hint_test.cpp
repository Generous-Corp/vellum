// The hint that keeps SDL from ending the loop of a hidden window belongs to the
// whole process. A program with SDL windows of its own needs it back afterwards.

#include "framework_test.hpp"

#include "sdl_quit_hint.hpp"

#include <string>

#ifdef _WIN32
#include <vellum/platform/win32_sane.hpp>
#endif

namespace {

using vellum::view::SdlNoQuitOnLastWindow;

constexpr const char* hint = SDL_HINT_QUIT_ON_LAST_WINDOW_CLOSE;

std::string value() {
    const char* now = SDL_GetHint(hint);
    return now ? now : "unset";
}

FRAMEWORK_TEST(an_unset_hint_is_unset_again) {
    CHECK(value() == "unset");
    {
        const SdlNoQuitOnLastWindow outer;
        CHECK(value() == "0");
        { const SdlNoQuitOnLastWindow inner; }
        CHECK(value() == "0");
    }
    CHECK(value() == "unset");
}

FRAMEWORK_TEST(a_value_the_program_set_survives) {
    for (const auto priority : {SDL_HINT_DEFAULT, SDL_HINT_NORMAL}) {
        CHECK(SDL_SetHintWithPriority(hint, "1", priority));
        {
            const SdlNoQuitOnLastWindow scope;
            CHECK(value() == "0");
        }
        CHECK(value() == "1");
        // At the priority it had, so the program can go on setting it.
        CHECK(SDL_SetHintWithPriority(hint, "0", priority));
        SDL_ResetHint(hint);
    }
    CHECK(SDL_SetHintWithPriority(hint, "1", SDL_HINT_OVERRIDE));
    {
        const SdlNoQuitOnLastWindow scope;
        CHECK(value() == "1");
    }
    CHECK(value() == "1");
    SDL_ResetHint(hint);
    {
        const SdlNoQuitOnLastWindow scope;
        CHECK(SDL_SetHint(hint, "1"));
    }
    CHECK(value() == "1");
    SDL_ResetHint(hint);
}

#ifdef _WIN32

// Closes a window of the program's own, the only visible one, and tells whether
// SDL reported the program finished.
bool closing_quits() {
    SDL_Window* window = SDL_CreateWindow("the program's own", 200, 120, 0);
    CHECK(window != nullptr);
    if (!window) return false;
    SDL_PumpEvents();
    SDL_FlushEvents(SDL_EVENT_FIRST, SDL_EVENT_LAST);
    const auto handle = static_cast<HWND>(SDL_GetPointerProperty(
        SDL_GetWindowProperties(window), SDL_PROP_WINDOW_WIN32_HWND_POINTER, nullptr));
    CHECK(PostMessageW(handle, WM_CLOSE, 0, 0));
    bool closed = false, quit = false;
    for (int i = 0; i < 100 && !closed; ++i) {
        SDL_Event event;
        while (SDL_PollEvent(&event)) {
            closed |= event.type == SDL_EVENT_WINDOW_CLOSE_REQUESTED;
            quit |= event.type == SDL_EVENT_QUIT;
        }
        SDL_Delay(10);
    }
    CHECK(closed);
    SDL_DestroyWindow(window);
    return quit;
}

FRAMEWORK_TEST(the_programs_own_window_quits_again_after_the_loop) {
    CHECK(SDL_InitSubSystem(SDL_INIT_VIDEO));
    CHECK(closing_quits());
    {
        const SdlNoQuitOnLastWindow loop;
        CHECK(!closing_quits());
    }
    CHECK(closing_quits());
    SDL_QuitSubSystem(SDL_INIT_VIDEO);
}

#endif

} // namespace

int main() { return framework_test::run_all(); }
