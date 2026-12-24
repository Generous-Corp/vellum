#pragma once

// What a wheel event of the SDL window means to the views. SDL counts wheel
// notches for every device and does not say which device it was; how far a notch
// scrolls depends on the platform, as in the other window hosts.

#include <vellum/view/input_events.hpp>
#include <vellum/view/pointer_dispatch.hpp>

#include <SDL3/SDL.h>

#include <cstdint>
#include <cstring>

#if defined(_WIN32)
#include "../platform/win/wheel_setting.hpp"
#elif defined(__APPLE__)
#include <TargetConditionals.h>
#if TARGET_OS_OSX
#define VELLUM_SDL_READS_NATIVE_WHEEL 1
#include <deque>
#include <optional>
#endif
#endif

namespace vellum::view {

struct SdlWheel {
    float x = 0;  ///< Positive scrolls right.
    float y = 0;  ///< Positive scrolls down.
    WheelAttributes attributes;
};

#ifdef VELLUM_SDL_READS_NATIVE_WHEEL
/// The AppKit event that SDL is turning into `event` right now, or nothing when
/// `event` came from somewhere else.
std::optional<SdlWheel> native_wheel_behind(const SDL_MouseWheelEvent& event);
#endif

/// Create it after SDL_Init and destroy it before SDL_Quit.
class SdlWheelReader {
public:
    SdlWheelReader() {
#ifdef VELLUM_SDL_READS_NATIVE_WHEEL
        SDL_AddEventWatch(&SdlWheelReader::note, this);
#endif
    }
    ~SdlWheelReader() {
#ifdef VELLUM_SDL_READS_NATIVE_WHEEL
        SDL_RemoveEventWatch(&SdlWheelReader::note, this);
#endif
    }
    SdlWheelReader(const SdlWheelReader&) = delete;
    SdlWheelReader& operator=(const SdlWheelReader&) = delete;

    /// SDL's `direction` stays unused: the values already point the way the user
    /// chose, and it only says how to get back to the way the device turned.
    SdlWheel read(const SDL_MouseWheelEvent& event, std::uint16_t modifiers) {
        SdlWheel wheel{event.x, -event.y, {}};
#if defined(_WIN32)
        const auto distance = win_input::user_wheel_distance(/*horizontal=*/event.y == 0);
        wheel.attributes.precise = false;
        wheel.attributes.pixels_per_line = distance.pixels_per_step;
        wheel.attributes.by_page = distance.by_page;
#elif defined(VELLUM_SDL_READS_NATIVE_WHEEL)
        // An event the application pushed itself counts notches, as SDL documents.
        wheel.attributes.precise = false;
        for (auto it = noted_.begin(); it != noted_.end(); ++it) {
            if (it->timestamp != event.timestamp || it->x != event.x || it->y != event.y) continue;
            wheel = it->wheel;
            noted_.erase(noted_.begin(), it + 1);
            break;
        }
#else
        // On Wayland SDL drops what kind of device it was, and a continuous
        // device sends something other than notches, so the value stays as it is.
        if (const char* driver = SDL_GetCurrentVideoDriver();
            driver && std::strcmp(driver, "x11") == 0) {
            wheel.attributes.precise = false;
            wheel.attributes.pixels_per_line = MouseEvent::kScrollPixelsPerNotchX11;
        }
#endif
        wheel.attributes.modifiers = modifiers;
        return wheel;
    }

private:
#ifdef VELLUM_SDL_READS_NATIVE_WHEEL
    struct Noted {
        Uint64 timestamp;
        float x;
        float y;
        SdlWheel wheel;
    };

    // SDL calls this while it handles the native event, before it queues its own.
    static bool SDLCALL note(void* self, SDL_Event* event) {
        if (event->type != SDL_EVENT_MOUSE_WHEEL) return true;
        const auto native = native_wheel_behind(event->wheel);
        if (!native) return true;
        auto& noted = static_cast<SdlWheelReader*>(self)->noted_;
        // An event that was flushed from SDL's queue is never read.
        if (noted.size() == 256) noted.pop_front();
        noted.push_back({event->wheel.timestamp, event->wheel.x, event->wheel.y, *native});
        return true;
    }

    std::deque<Noted> noted_;
#endif
};

} // namespace vellum::view
