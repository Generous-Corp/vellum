#pragma once

#include <SDL3/SDL.h>

#include <optional>
#include <string>
#include <string_view>

namespace vellum::view {

/// While it exists, SDL sends no quit event when the last visible window closes.
/// The hint belongs to the whole process, so what was there before comes back. A
/// value from the environment or of SDL's highest priority stays in force.
class SdlNoQuitOnLastWindow {
public:
    SdlNoQuitOnLastWindow() {
        if (const char* value = SDL_GetHint(name)) before_ = value;
        // The lowest priority that works, so the program can still set its own.
        for (const auto priority : {SDL_HINT_DEFAULT, SDL_HINT_NORMAL}) {
            if (!SDL_SetHintWithPriority(name, off, priority)) continue;
            priority_ = priority;
            return;
        }
    }
    ~SdlNoQuitOnLastWindow() {
        const char* value = SDL_GetHint(name);
        // The program may have set its own value meanwhile.
        if (!priority_ || !value || std::string_view(value) != off) return;
        if (before_) SDL_SetHintWithPriority(name, before_->c_str(), *priority_);
        else SDL_ResetHint(name);
    }
    SdlNoQuitOnLastWindow(const SdlNoQuitOnLastWindow&) = delete;
    SdlNoQuitOnLastWindow& operator=(const SdlNoQuitOnLastWindow&) = delete;

private:
    static constexpr const char* name = SDL_HINT_QUIT_ON_LAST_WINDOW_CLOSE;
    static constexpr const char* off = "0";
    std::optional<std::string> before_;
    std::optional<SDL_HintPriority> priority_;
};

} // namespace vellum::view
