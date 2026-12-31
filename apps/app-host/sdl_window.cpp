#include "sdl_window.hpp"

#include "frame_failure_log_policy.hpp"
#include "headless.hpp"
#include "window_session.hpp"

#include <SDL3/SDL.h>
#include <vellum/graphics/dawn_native_bootstrap.hpp>
#include <vellum/graphics/frame_driver.hpp>
#include <vellum/graphics/skia_dawn_surface.hpp>

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <iostream>
#include <memory>
#include <string>
#include <utility>

namespace vellum::app_host {

namespace {

using graphics::FrameDriver;
using graphics::Point;
using graphics::PointerModifiers;
using graphics::SkiaDawnSurface;

/// How long the loop sleeps when nothing happens, and so how late a timer runs.
constexpr std::uint64_t kTurn = 16;
/// Time the computer slept or the window was held is not script time.
constexpr std::uint64_t kLongestTurn = 250;

PointerModifiers modifiers(SDL_Keymod held) {
    return {.shift = (held & SDL_KMOD_SHIFT) != 0,
            .control = (held & SDL_KMOD_CTRL) != 0,
            .alt = (held & SDL_KMOD_ALT) != 0,
            .meta = (held & SDL_KMOD_GUI) != 0};
}

std::string key_name(SDL_Keycode key) {
    switch (key) {
        case SDLK_RETURN: case SDLK_KP_ENTER: return "Enter";
        case SDLK_ESCAPE: return "Escape";
        case SDLK_BACKSPACE: return "Backspace";
        case SDLK_DELETE: return "Delete";
        case SDLK_HOME: return "Home";
        case SDLK_END: return "End";
        case SDLK_LEFT: return "ArrowLeft";
        case SDLK_RIGHT: return "ArrowRight";
        case SDLK_UP: return "ArrowUp";
        case SDLK_DOWN: return "ArrowDown";
        default: return key >= ' ' && key <= '~' ? std::string(1, static_cast<char>(key)) : "";
    }
}

class AppWindow final {
public:
    AppWindow(WindowSession& session, std::string title)
        : session_(session), title_(std::move(title)) {}
    AppWindow(const AppWindow&) = delete;
    AppWindow& operator=(const AppWindow&) = delete;
    ~AppWindow() {
        driver_.reset();
        surface_.reset();
        if (window_ != nullptr) SDL_DestroyWindow(window_);
        SDL_Quit();
    }

    bool open(std::string* error) {
#if !defined(_WIN32)
        // The renderer draws into X11 windows; Wayland desktops run those too.
        SDL_SetHint(SDL_HINT_VIDEO_DRIVER, "x11");
#endif
        // The click that activates a window also counts, as in other windows here.
        SDL_SetHint(SDL_HINT_MOUSE_FOCUS_CLICKTHROUGH, "1");
        if (!SDL_Init(SDL_INIT_VIDEO)) return sdl_failed("the window system", error);
        window_ = SDL_CreateWindow(title_.c_str(), points(session_.scene().width),
                                   points(session_.scene().height),
                                   SDL_WINDOW_HIDDEN | SDL_WINDOW_HIGH_PIXEL_DENSITY);
        if (window_ == nullptr) return sdl_failed("a window", error);
        fit();
        SDL_SetWindowPosition(window_, SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED);
        SkiaDawnSurface::Config::X11NativeHandle x11;
        SkiaDawnSurface::Config config{
            .width = static_cast<std::uint32_t>(points(session_.scene().width)),
            .height = static_cast<std::uint32_t>(points(session_.scene().height)),
            .scale = scale_,
            .native_surface_handle = native_handle(x11)};
        if (config.native_surface_handle == nullptr) return sdl_failed("a window to draw in", error);
        if (!register_native_dawn_bootstrap(error)) return false;
        surface_ = SkiaDawnSurface::create(config, error);
        if (!surface_ || !validate_gpu(*surface_, true, error)) return false;
        driver_ = std::make_unique<FrameDriver>(
            [this](const graphics::Scene& scene, std::string* failure) {
                return surface_->render_incremental(scene, failure);
            });
        return SDL_ShowWindow(window_) || sdl_failed("a visible window", error);
    }

    void run() {
        auto last = SDL_GetTicks();
        while (open_) {
            SDL_Event event;
            const auto spent = std::min(SDL_GetTicks() - last, kTurn);
            if (SDL_WaitEventTimeout(&event, static_cast<Sint32>(kTurn - spent))) {
                do handle(event);
                while (open_ && SDL_PollEvent(&event));
            }
            if (!open_) break;
            const auto now = SDL_GetTicks();
            std::string error;
            report(session_.advance(std::min(now - last, kLongestTurn), &error), error);
            last = now;
            update_text_input();
            draw();
        }
    }

private:
    static int points(float length) { return std::max(1, static_cast<int>(length)); }

    static bool sdl_failed(const char* what, std::string* error) {
        *error = std::string("could not get ") + what + ": " + SDL_GetError();
        return false;
    }

    static void report(bool succeeded, const std::string& error) {
        if (!succeeded) std::cerr << "application error: " << error << std::endl;
    }

    void* native_handle(SkiaDawnSurface::Config::X11NativeHandle& x11) const {
        const auto properties = SDL_GetWindowProperties(window_);
#if defined(_WIN32)
        (void)x11;
        return SDL_GetPointerProperty(properties, SDL_PROP_WINDOW_WIN32_HWND_POINTER, nullptr);
#else
        x11.display = SDL_GetPointerProperty(properties, SDL_PROP_WINDOW_X11_DISPLAY_POINTER, nullptr);
        x11.window = static_cast<unsigned long>(
            SDL_GetNumberProperty(properties, SDL_PROP_WINDOW_X11_WINDOW_NUMBER, 0));
        return x11.display != nullptr && x11.window != 0 ? &x11 : nullptr;
#endif
    }

    /// Sizes the window for its display. SDL measures windows and the pointer
    /// in units that are pixels on some systems and points on others.
    void fit() {
        const float scale = SDL_GetWindowDisplayScale(window_);
        const float density = SDL_GetWindowPixelDensity(window_);
        scale_ = scale > 0.0F ? scale : 1.0F;
        units_ = density > 0.0F ? scale_ / density : scale_;
        const auto units = [&](float length) {
            return static_cast<int>(std::lround(static_cast<float>(points(length)) * units_));
        };
        SDL_SetWindowSize(window_, units(session_.scene().width), units(session_.scene().height));
    }

    [[nodiscard]] Point at(float x, float y) const { return {x / units_, y / units_}; }

    void handle(const SDL_Event& event) {
        if (event.type == SDL_EVENT_MOUSE_MOTION)
            std::cout << "PROBE motion " << event.motion.x << "," << event.motion.y << " t " << SDL_GetTicks() << std::endl;
        if (event.type == SDL_EVENT_MOUSE_BUTTON_DOWN)
            std::cout << "PROBE down " << event.button.x << "," << event.button.y << " t " << SDL_GetTicks() << std::endl;
        if (event.type != SDL_EVENT_MOUSE_MOTION)
            std::cout << "PROBE event 0x" << std::hex << event.type << std::dec << " focus "
                      << (SDL_GetKeyboardFocus() == window_) << " input " << SDL_TextInputActive(window_)
                      << " field " << (session_.focused_input() != nullptr)
                      << " key " << (event.type == SDL_EVENT_KEY_DOWN ? event.key.key : 0)
                      << " text " << (event.type == SDL_EVENT_TEXT_INPUT ? event.text.text : "")
                      << " t " << SDL_GetTicks() << std::endl;
        std::string error;
        const auto held = modifiers(SDL_GetModState());
        bool succeeded = true;
        switch (event.type) {
            case SDL_EVENT_QUIT:
            case SDL_EVENT_WINDOW_CLOSE_REQUESTED:
                open_ = false;
                break;
            case SDL_EVENT_WINDOW_EXPOSED:
            case SDL_EVENT_WINDOW_RESTORED:
                driver_->request_frame();
                break;
            case SDL_EVENT_WINDOW_DISPLAY_SCALE_CHANGED:
                fit();
                succeeded = surface_->resize(
                    static_cast<std::uint32_t>(points(session_.scene().width)),
                    static_cast<std::uint32_t>(points(session_.scene().height)), scale_, &error);
                driver_->request_frame();
                break;
            case SDL_EVENT_WINDOW_FOCUS_LOST:
                succeeded = session_.focus_lost(&error);
                break;
            case SDL_EVENT_WINDOW_MOUSE_LEAVE:
                succeeded = session_.pointer_leave(&error);
                break;
            case SDL_EVENT_MOUSE_MOTION:
                succeeded = session_.pointer_move(at(event.motion.x, event.motion.y), held, &error);
                break;
            case SDL_EVENT_MOUSE_BUTTON_DOWN:
                if (event.button.button == SDL_BUTTON_LEFT)
                    succeeded = session_.pointer_down(at(event.button.x, event.button.y), held, &error);
                break;
            case SDL_EVENT_MOUSE_BUTTON_UP:
                if (event.button.button == SDL_BUTTON_LEFT)
                    succeeded = session_.pointer_up(at(event.button.x, event.button.y), held, &error);
                break;
            case SDL_EVENT_MOUSE_WHEEL:
                // Ten points a notch, and the signs of the macOS window.
                succeeded = session_.pointer_wheel(at(event.wheel.mouse_x, event.wheel.mouse_y),
                    {event.wheel.x * -10.0F, event.wheel.y * 10.0F}, held, &error);
                break;
            case SDL_EVENT_KEY_DOWN:
                // While an input method composes, the keys are its own.
                if (!session_.composing())
                    succeeded = session_.key_down({static_cast<std::uint32_t>(event.key.scancode),
                        key_name(event.key.key), modifiers(event.key.mod), event.key.repeat}, &error);
                break;
            case SDL_EVENT_KEY_UP:
                succeeded = session_.key_up(static_cast<std::uint32_t>(event.key.scancode), &error);
                break;
            case SDL_EVENT_TEXT_EDITING:
                // A negative start means the cursor is after the text.
                succeeded = session_.compose(event.edit.text,
                                             static_cast<std::size_t>(event.edit.start), &error);
                break;
            case SDL_EVENT_TEXT_INPUT:
                succeeded = session_.insert_text(event.text.text, &error);
                break;
            default:
                break;
        }
        report(succeeded, error);
    }

    /// Input methods run only while a field has the focus.
    void update_text_input() {
        const bool wanted = session_.focused_input() != nullptr;
        if (wanted == SDL_TextInputActive(window_)) return;
        std::cout << "PROBE wanted " << wanted << " t " << SDL_GetTicks() << std::endl;
        if (wanted) std::cout << "PROBE start " << SDL_StartTextInput(window_) << " " << SDL_GetError() << std::endl;
        else SDL_StopTextInput(window_);
    }

    void draw() {
        if (session_.take_changed()) driver_->request_frame();
        if ((SDL_GetWindowFlags(window_) & SDL_WINDOW_MINIMIZED) != 0U) {
            driver_->suspend();
            return;
        }
        if (!animating_ && !driver_->frame_requested()) return;
        const double now = static_cast<double>(SDL_GetTicksNS()) / 1e9;
        const auto frame = driver_->frame(session_.scene(), now);
        animating_ = frame.needs_next_frame;
        if (!frame.render_ok) {
            const auto decision = failures_.observe(now);
            if (decision.write)
                std::cerr << "frame failed: " << frame.error << " (" << decision.suppressed
                          << " more since the last report)" << std::endl;
        } else if (frame.rendered && !drawn_) {
            drawn_ = true;
            const auto& evidence = surface_->evidence();
            std::cout << "vellum window=ok backend=" << evidence.backend << " adapter=\""
                      << evidence.adapter << "\" scale=" << scale_ << std::endl;
        }
    }

    WindowSession& session_;
    std::string title_;
    SDL_Window* window_ = nullptr;
    std::unique_ptr<SkiaDawnSurface> surface_;
    std::unique_ptr<FrameDriver> driver_;
    FrameFailureLogPolicy failures_;
    /// Pixels in a point, and window units in a point.
    float scale_ = 1.0F;
    float units_ = 1.0F;
    bool open_ = true;
    bool animating_ = false;
    bool drawn_ = false;
};

}  // namespace

int run_window(const Options& options, std::string_view bundle,
               const std::optional<PackagedApplication>& packaged,
               const authoring::JsApplicationOptions& application_options) {
    if (!options.service_capabilities.empty()) {
        std::cerr << "service capabilities need a run without a window\n";
        return 2;
    }
    std::string error;
    const auto session = WindowSession::create(bundle, application_options, options.components,
                                               packaged ? packaged->state_file : options.state_file,
                                               &error);
    if (!session) {
        std::cerr << error << '\n';
        return 1;
    }
    if (packaged)
        SDL_SetAppMetadata(packaged->name.c_str(), packaged->version.c_str(),
                           packaged->identifier.c_str());
    AppWindow window(*session, packaged ? packaged->name : "Vellum Application");
    if (!window.open(&error)) {
        std::cerr << error << '\n';
        return 1;
    }
    window.run();
    return 0;
}

}  // namespace vellum::app_host
