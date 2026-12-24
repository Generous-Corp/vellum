#include <vellum/view/sdl_window_host.hpp>

#ifdef PULP_HAS_SDL3

#include <SDL3/SDL.h>
#include <vellum/canvas/canvas.hpp>
#include <vellum/events/main_thread_dispatcher.hpp>
#include <vellum/platform/test_visibility.hpp>
#include <vellum/runtime/trace.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/drag_drop.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/hover_cursor.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/view_lifecycle.hpp>
#include <vellum/view/ui_components.hpp>
#include "sdl_wheel.hpp"
#ifdef _WIN32
#include "../platform/win/accessibility_win_internal.hpp"
#endif
#ifdef PULP_HAS_SKIA
#include "include/core/SkCanvas.h"
#include "include/core/SkColorType.h"
#include "include/core/SkImageInfo.h"
#include "include/core/SkPixmap.h"
#include "include/core/SkSurface.h"
#include <vellum/canvas/skia_canvas.hpp>
#endif
#include <cmath>
#include <cstdint> // uintptr_t (X11 Window id for outbound file drag)
#include <deque>
#include <iostream>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

// On macOS, use CoreGraphics canvas for rendering into SDL surface
#ifdef __APPLE__
#include <TargetConditionals.h>
#include <vellum/canvas/cg_canvas.hpp>
#endif

// Whether this platform defines init_accessibility(). Android and iOS do not,
// so this host holds no provider there.
#if defined(__ANDROID__) || (defined(__APPLE__) && TARGET_OS_IPHONE)
#define VELLUM_SDL_HOST_HAS_ACCESSIBILITY_PROVIDER 0
#else
#define VELLUM_SDL_HOST_HAS_ACCESSIBILITY_PROVIDER 1
#endif

namespace vellum::view {

namespace {

// RDP/UTM sessions can expose a valid display while SDL cannot provide a
// work-area rectangle.  Falling back to the full display bounds keeps the
// standalone window centered and fitted instead of preserving an off-screen
// position from a previous desktop arrangement.
bool get_display_work_bounds(SDL_DisplayID display, SDL_Rect& bounds) {
    if (display != 0 && SDL_GetDisplayUsableBounds(display, &bounds))
        return true;
    if (display != 0 && SDL_GetDisplayBounds(display, &bounds))
        return true;
    const auto primary = SDL_GetPrimaryDisplay();
    if (primary != 0 && SDL_GetDisplayUsableBounds(primary, &bounds))
        return true;
    return primary != 0 && SDL_GetDisplayBounds(primary, &bounds);
}

} // namespace

class SdlWindowHostImpl : public SdlWindowHost {
  public:
    SdlWindowHostImpl(View& root, Options options) : root_(root), options_(std::move(options)) {

        // The SDL host (the Windows / Linux standalone window) previously owned
        // no FrameClock and advanced no animation at all: widget hover/thumb
        // animations, CSS timelines, and FrameClock subscribers were frozen on
        // those platforms. It now runs the same measured-dt frame-pump contract
        // as the Apple hosts (host_frame_pump.hpp).
        root_.set_frame_clock(&frame_clock_);

        if (!SDL_Init(SDL_INIT_VIDEO)) {
            std::cerr << "[pulp] SDL_Init failed: " << SDL_GetError() << "\n";
            return;
        }
        wheel_.emplace();

        window_ = SDL_CreateWindow(
            options_.title.c_str(),
            static_cast<int>(options_.width),
            static_cast<int>(options_.height),
            (options_.resizable ? SDL_WINDOW_RESIZABLE : 0) |
                // show() shows a test's window, once it is off the screen.
                (options_.visible && !platform::test_windows_offscreen() ? 0 : SDL_WINDOW_HIDDEN) |
                SDL_WINDOW_HIGH_PIXEL_DENSITY
        );

        if (!window_) {
            std::cerr << "[pulp] SDL_CreateWindow failed: " << SDL_GetError() << "\n";
            return;
        }

        // SDL remembers a window position across launches.  A remembered
        // position from a larger RDP/display arrangement can leave the editor
        // half off-screen on a smaller UTM desktop, so clamp and center the
        // initial client area against the current usable display bounds.
        SDL_Rect usable{};
        const auto display = SDL_GetDisplayForWindow(window_);
        if (get_display_work_bounds(display, usable)) {
            const int margin = 8;
            const int max_width = std::max(1, usable.w - margin * 2);
            const int max_height = std::max(1, usable.h - margin * 2);
            int fitted_width = static_cast<int>(options_.width);
            int fitted_height = static_cast<int>(options_.height);
            if (fitted_width > max_width || fitted_height > max_height) {
                const float scale = std::min(static_cast<float>(max_width) / fitted_width,
                                             static_cast<float>(max_height) / fitted_height);
                fitted_width = std::max(1, static_cast<int>(fitted_width * scale));
                fitted_height = std::max(1, static_cast<int>(fitted_height * scale));
                SDL_SetWindowSize(window_, fitted_width, fitted_height);
            }
            SDL_SetWindowPosition(window_, SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED);
        }

        renderer_ = SDL_CreateRenderer(window_, nullptr);
        if (!renderer_) {
            std::cerr << "[pulp] SDL_CreateRenderer failed: " << SDL_GetError() << "\n";
        }
#ifdef _WIN32
        install_uia_window_subclass(root_, static_cast<HWND>(native_content_view_handle()),
                                    accessibility_, [this] {
            const auto size = paint_dimensions();
            const auto viewport = paint_viewport(size);
            return UiaClientTransform{viewport.sx, viewport.sy, viewport.tx, viewport.ty};
        });
#endif
        if (platform::test_windows_offscreen()) show();
    }

    ~SdlWindowHostImpl() {
        *alive_ = false;
#if VELLUM_SDL_HOST_HAS_ACCESSIBILITY_PROVIDER && !defined(_WIN32)
        accessibility_.release();
#endif
        root_.set_frame_clock(nullptr);
        shutdown_dispatcher();
#ifdef PULP_HAS_SKIA
        if (texture_)
            SDL_DestroyTexture(texture_);
#endif
        if (cursor_) SDL_DestroyCursor(cursor_);
        if (renderer_) SDL_DestroyRenderer(renderer_);
        if (window_) SDL_DestroyWindow(window_);
        wheel_.reset();
        SDL_Quit();
    }

    void show() {
        if (!window_ || !options_.visible) return;
        // A test's window is shown beside every display, transparent and not
        // activated. Wayland offers neither the place nor the transparency.
        if (platform::test_windows_offscreen()) {
            SDL_SetHint(SDL_HINT_WINDOW_ACTIVATE_WHEN_SHOWN, "0");
            SDL_SetWindowPosition(window_, -32000, -32000);
            SDL_SetWindowOpacity(window_, 0.0f);
        }
        SDL_ShowWindow(window_);
    }

    void hide() {
        if (window_) SDL_HideWindow(window_);
    }

    void repaint() {
        needs_repaint_ = true;
    }

    void set_idle_callback(std::function<void()> cb) {
        idle_callback_ = std::move(cb);
    }

    void request_content_size(float width, float height) {
        if (!window_ || width <= 0.0f || height <= 0.0f)
            return;
        int w = static_cast<int>(std::lround(width));
        int h = static_cast<int>(std::lround(height));
        SDL_Rect usable{};
        const auto display = SDL_GetDisplayForWindow(window_);
        if (get_display_work_bounds(display, usable)) {
            const int margin = 8;
            const int max_width = std::max(1, usable.w - margin * 2);
            const int max_height = std::max(1, usable.h - margin * 2);
            const float scale = std::min(1.0f, std::min(static_cast<float>(max_width) / w,
                                                        static_cast<float>(max_height) / h));
            w = std::max(1, static_cast<int>(w * scale));
            h = std::max(1, static_cast<int>(h * scale));
        }
        SDL_SetWindowSize(window_, w, h);
        needs_repaint_ = true;
    }

    void set_fixed_aspect_ratio(float ratio) {
        fixed_aspect_ratio_ = ratio > 0.0f ? ratio : 0.0f;
        if (window_ && fixed_aspect_ratio_ > 0.0f)
            SDL_SetWindowAspectRatio(window_, fixed_aspect_ratio_, fixed_aspect_ratio_);
    }

    void set_design_viewport(float width, float height) {
        design_width_ = width > 0.0f ? width : 0.0f;
        design_height_ = height > 0.0f ? height : 0.0f;
        needs_repaint_ = true;
    }

    void set_close_callback(std::function<void()> cb) {
        close_callback_ = std::move(cb);
    }

    void run_event_loop() {
        if (!window_ || !renderer_) return;

        show();
        SDL_StartTextInput(window_);
        register_dispatcher();

#if VELLUM_SDL_HOST_HAS_ACCESSIBILITY_PROVIDER && !defined(_WIN32)
        // Linux exports the accessible tree over D-Bus for the event loop,
        // which pumps the provider each iteration. Neither TalkBack on
        // Android nor VoiceOver on iOS is wired up for this host.
        accessibility_ = AccessibilityRegistration(init_accessibility(root_, nullptr));
#endif

        bool running = true;
        needs_repaint_ = true;

        while (running) {
            SDL_Event event;
            while (SDL_PollEvent(&event)) {
                switch (event.type) {
                    case SDL_EVENT_QUIT:
                        running = false;
                        break;
                    case SDL_EVENT_WINDOW_CLOSE_REQUESTED:
                        running = false;
                        break;
                    case SDL_EVENT_WINDOW_RESIZED:
                    case SDL_EVENT_WINDOW_EXPOSED:
                        needs_repaint_ = true;
                        break;
                    case SDL_EVENT_KEY_DOWN:
                    case SDL_EVENT_KEY_UP: {
                        const auto key = key_code(event.key.key);
                        route_plugin_key(root_, {{key, modifiers(event.key.mod),
                                                  event.key.down, event.key.repeat},
                                                 static_cast<int>(key) >= 256, true});
                        needs_repaint_ = true;
                        break;
                    }
                    case SDL_EVENT_TEXT_INPUT:
                        if (auto* focus = focused_input_under_root(root_);
                            focus && focus->accepts_text_input())
                            deliver_text_input(*focus, {event.text.text});
                        needs_repaint_ = true;
                        break;
                    case SDL_EVENT_WINDOW_FOCUS_LOST:
                        // The releases may never arrive: every button counts as up.
                        if (!cancel_pointer(/*buttons_lost=*/true)) return;
                        break;
                    case SDL_EVENT_WINDOW_MOUSE_ENTER: {
                        float x = 0, y = 0;
                        SDL_GetMouseState(&x, &y);
                        hover_cursor_.set_pointer(window_to_root(x, y));
                        needs_repaint_ = true;
                        break;
                    }
                    case SDL_EVENT_WINDOW_MOUSE_LEAVE:
                        SDL_ShowCursor();
                        hover_cursor_.clear_pointer();
                        root_.simulate_hover({-1, -1});
                        needs_repaint_ = true;
                        break;
                    case SDL_EVENT_MOUSE_BUTTON_DOWN:
                        if (!pointer_down(event.button)) return;
                        break;
                    case SDL_EVENT_MOUSE_MOTION: {
                        const Point point = window_to_root(event.motion.x, event.motion.y);
                        hover_cursor_.set_pointer(point);
                        // The motion's own button state also catches a release
                        // SDL never delivered. Its callbacks may destroy this
                        // host; then the loop stops without touching it.
                        const auto alive = alive_;
                        const bool capture_ended = pointer_.motion(
                            point, modifiers(SDL_GetModState()), held_mask(event.motion.state));
                        if (!*alive) return;
                        if (capture_ended) SDL_CaptureMouse(false);
                        needs_repaint_ = true;
                        break;
                    }
                    case SDL_EVENT_MOUSE_BUTTON_UP:
                        if (!pointer_up(event.button)) return;
                        break;
                    case SDL_EVENT_MOUSE_WHEEL: {
                        const auto point = window_to_root(event.wheel.mouse_x, event.wheel.mouse_y);
                        const auto alive = alive_;
                        const SdlWheel wheel =
                            wheel_->read(event.wheel, modifiers(SDL_GetModState()));
                        deliver_mouse_wheel(root_, point, wheel.x, wheel.y, wheel.attributes,
                                            WheelHost{});
                        if (!*alive) return;
                        needs_repaint_ = true;
                        break;
                    }
                    // Native drag-and-drop. SDL3 abstracts Win OLE / Linux XDND
                    // (and macOS) into normalized drop events and delivers each
                    // dropped file as its own SDL_EVENT_DROP_FILE, bracketed by
                    // BEGIN/COMPLETE. We accumulate the files across the sequence
                    // and route the batch into the view tree via the shared
                    // dispatch core (drag_drop.cpp).
                    case SDL_EVENT_DROP_BEGIN:
                        pending_drop_files_.clear();
                        pending_drop_pos_ = window_to_root(event.drop.x, event.drop.y);
                        break;
                    case SDL_EVENT_DROP_FILE:
                        if (event.drop.data) pending_drop_files_.emplace_back(event.drop.data);
                        pending_drop_pos_ = window_to_root(event.drop.x, event.drop.y);
                        break;
                    case SDL_EVENT_DROP_TEXT:
                        if (event.drop.data) {
                            DropData d;
                            d.type = DropData::Type::text;
                            d.text = event.drop.data;
                            dispatch_drop(root_, drag_session_, d,
                                          window_to_root(event.drop.x, event.drop.y));
                            needs_repaint_ = true;
                        }
                        break;
                    case SDL_EVENT_DROP_POSITION:
                        // Hover feedback while dragging over the window. The file
                        // list is only known once DROP_FILE events arrive, so this
                        // updates highlight state only when we already have paths.
                        if (!pending_drop_files_.empty()) {
                            DropData d;
                            d.type = DropData::Type::files;
                            d.file_paths = pending_drop_files_;
                            dispatch_drag_move(root_, drag_session_, d,
                                               window_to_root(event.drop.x, event.drop.y));
                            needs_repaint_ = true;
                        }
                        break;
                    case SDL_EVENT_DROP_COMPLETE:
                        if (!pending_drop_files_.empty()) {
                            DropData d;
                            d.type = DropData::Type::files;
                            d.file_paths = std::move(pending_drop_files_);
                            dispatch_drop(root_, drag_session_, d, pending_drop_pos_);
                            pending_drop_files_.clear();
                            needs_repaint_ = true;
                        } else {
                            dispatch_drag_exit(root_, drag_session_);
                        }
                        break;
                    default:
                        break;
                }
            }

            drain_dispatcher_tasks();
            // Content may have moved under a still pointer: settle hover before
            // resolving the cursor. A hover callback may destroy this host, and
            // then the loop must stop without touching it.
            // A hover change alters what this iteration paints, so it owes a
            // frame; the frame gate below reads needs_repaint_.
            {
                const auto alive = alive_;
                const bool repaint_owed = settle_stationary_hover_for_frame(root_, needs_repaint_);
                if (!*alive) return;
                needs_repaint_ = repaint_owed;
            }
            publish_cursor();

            // Service inbound accessibility IPC (Linux AT-SPI registry / Orca
            // method calls on the exported View tree). Cheap when no assistive
            // tech is connected; a no-op on the sentinel handle.
#if defined(__linux__) && !defined(__ANDROID__)
            {
                // Component calls report the geometry the user sees: where the
                // window sits on screen and how the root view sits in it.
                int origin_x = 0, origin_y = 0;
                if (SDL_GetWindowPosition(window_, &origin_x, &origin_y)) {
                    const ViewportTransform t = viewport_transform();
                    accessibility_set_window_geometry(accessibility_.get(), origin_x, origin_y,
                                                      t.scale, t.tx, t.ty);
                }
            }
#endif
#if VELLUM_SDL_HOST_HAS_ACCESSIBILITY_PROVIDER
            accessibility_pump(accessibility_.get());
#endif

            // A callback may destroy this host, and the clock with it.
            const EditorCallScope call;
            const auto alive = alive_;
            if (const auto idle = idle_callback_)
                idle();
            if (!*alive)
                return;

            // One measured dt per loop iteration, from SDL's monotonic
            // performance counter — never the 16 ms the delay below ASKS for
            // (the loop body takes time, the OS oversleeps, and a busy frame
            // slips). begin_host_frame pumps the activity probes and decides
            // whether this iteration composites; advance_host_frame then drives
            // the FrameClock, widget animations, and CSS timelines by that ONE dt.
            const double now =
                static_cast<double>(SDL_GetPerformanceCounter()) /
                static_cast<double>(SDL_GetPerformanceFrequency());
            const auto tick = begin_host_frame(&root_, frame_clock_, frame_pump_,
                                               now, needs_repaint_);
            if (tick.closed)
                return;
            if (tick.should_render) {
                if (!advance_host_frame(&root_, frame_clock_, tick.dt))
                    return;
                render_frame();
                needs_repaint_ = false;
            }

            SDL_Delay(16); // ~60fps
        }

        if (!cancel_pointer(/*buttons_lost=*/true)) return;
        SDL_StopTextInput(window_);
#if VELLUM_SDL_HOST_HAS_ACCESSIBILITY_PROVIDER && !defined(_WIN32)
        accessibility_.release();
#endif
        shutdown_dispatcher();
        if (close_callback_) close_callback_();
    }

    // ── Platform feature overrides (SDL3, Linux/Windows) ──────────────

    // Native window handle for outbound file drag (View::start_file_drag's free
    // begin_file_drag backend). HWND on Windows — the OLE DoDragDrop backend
    // ignores its value, but the cross-platform call site guards on non-null;
    // the X11 Window id on Linux (the XDND source backend opens its own Display
    // from it). Wayland / unsupported → nullptr, so the drag degrades to false.
    void* native_content_view_handle() const override {
        if (!window_) return nullptr;
        SDL_PropertiesID props = SDL_GetWindowProperties(window_);
#if defined(_WIN32)
        return SDL_GetPointerProperty(props, SDL_PROP_WINDOW_WIN32_HWND_POINTER,
                                      nullptr);
#elif defined(__linux__)
        return reinterpret_cast<void*>(static_cast<uintptr_t>(
            SDL_GetNumberProperty(props, SDL_PROP_WINDOW_X11_WINDOW_NUMBER, 0)));
#else
        return nullptr;
#endif
    }

    void set_mouse_relative_mode(bool enabled) {
        if (window_) SDL_SetWindowRelativeMouseMode(window_, enabled);
    }

    float dpi_scale() const {
        if (!window_) return 1.0f;
        return SDL_GetWindowDisplayScale(window_);
    }

    Size max_dimensions() const {
        SDL_DisplayID display = window_ ? SDL_GetDisplayForWindow(window_) : SDL_GetPrimaryDisplay();
        const SDL_DisplayMode* mode = SDL_GetCurrentDisplayMode(display);
        if (mode) return {static_cast<float>(mode->w), static_cast<float>(mode->h)};
        return {1920, 1080};
    }

    void set_always_on_top(bool on_top) {
        if (window_) SDL_SetWindowAlwaysOnTop(window_, on_top);
    }

    bool is_visible() const {
        return window_ && (SDL_GetWindowFlags(window_) & SDL_WINDOW_HIDDEN) == 0;
    }

private:
    View& root_;
    Options options_;
    SDL_Window* window_ = nullptr;
    SDL_Renderer* renderer_ = nullptr;
    std::optional<SdlWheelReader> wheel_;
    std::function<void()> close_callback_;
    std::function<void()> idle_callback_;
    bool needs_repaint_ = false;
    FrameClock frame_clock_;
    // Measured-dt source for the loop (SDL_GetPerformanceCounter).
    HostFramePump frame_pump_;

    // Windows binds the provider to the HWND lifetime. Linux pumps its
    // provider for the event loop and also releases it on early destruction.
#if VELLUM_SDL_HOST_HAS_ACCESSIBILITY_PROVIDER
    AccessibilityRegistration accessibility_;
#endif

    // Files accumulated across an in-flight native drag-drop sequence
    // (SDL_EVENT_DROP_BEGIN … DROP_FILE* … DROP_COMPLETE) and the last reported
    // drop position, both in window coordinates (== root coords here).
    std::vector<std::string> pending_drop_files_;
    Point pending_drop_pos_{0, 0};
    // Per-window drop hover state (owned here, not a process global).
    DragSession drag_session_;
    // Press, motion, release and cancel routing; this host adds only its SDL
    // work around it.
    HostPointerSession pointer_{root_};
    HoverCursorTracker hover_cursor_;
    SDL_Cursor* cursor_ = nullptr;
    // Cleared by the destructor; a hover callback may destroy the host from
    // inside its own event loop.
    std::shared_ptr<bool> alive_ = std::make_shared<bool>(true);

    static uint16_t modifiers(SDL_Keymod state) {
        uint16_t result = 0;
        if (state & SDL_KMOD_SHIFT) result |= kModShift;
        if (state & SDL_KMOD_CTRL) result |= kModCtrl;
        if (state & SDL_KMOD_ALT) result |= kModAlt;
        if (state & SDL_KMOD_GUI) result |= kModMeta;
#ifdef __APPLE__
        if (state & SDL_KMOD_GUI) result |= kModCmd;
#endif
        return result;
    }

    static KeyCode key_code(SDL_Keycode key) {
        switch (key) {
            case SDLK_LEFT: return KeyCode::left;
            case SDLK_RIGHT: return KeyCode::right;
            case SDLK_UP: return KeyCode::up;
            case SDLK_DOWN: return KeyCode::down;
            case SDLK_HOME: return KeyCode::home;
            case SDLK_END: return KeyCode::end_;
            case SDLK_PAGEUP: return KeyCode::page_up;
            case SDLK_PAGEDOWN: return KeyCode::page_down;
            case SDLK_BACKSPACE: return KeyCode::backspace;
            case SDLK_DELETE: return KeyCode::delete_;
            case SDLK_TAB: return KeyCode::tab;
            case SDLK_RETURN: case SDLK_KP_ENTER: return KeyCode::enter;
            case SDLK_ESCAPE: return KeyCode::escape;
            default:
                if (key >= SDLK_F1 && key <= SDLK_F12)
                    return static_cast<KeyCode>(static_cast<int>(KeyCode::f1) + key - SDLK_F1);
                return key >= 32 && key < 127 ? static_cast<KeyCode>(key) : KeyCode::unknown;
        }
    }

    // SDL's button state as HostPointerSession held-button bits.
    static std::uint8_t held_mask(SDL_MouseButtonFlags state) {
        std::uint8_t mask = 0;
        if (state & SDL_BUTTON_LMASK) mask |= HostPointerSession::button_bit(MouseButton::left);
        if (state & SDL_BUTTON_RMASK) mask |= HostPointerSession::button_bit(MouseButton::right);
        if (state & SDL_BUTTON_MMASK) mask |= HostPointerSession::button_bit(MouseButton::middle);
        return mask;
    }

    static MouseButton mouse_button(Uint8 button) {
        switch (button) {
            case SDL_BUTTON_LEFT: return MouseButton::left;
            case SDL_BUTTON_RIGHT: return MouseButton::right;
            case SDL_BUTTON_MIDDLE: return MouseButton::middle;
            default: return MouseButton::none;
        }
    }

    // Ends the captured press. `buttons_lost` when the window lost focus and
    // releases may never arrive.
    // Each of these runs widget and script callbacks, and one may destroy
    // this host. They return false when it did, having touched nothing of it;
    // the event loop then stops at once.

    // Ends the captured press. `buttons_lost` when the window lost focus and
    // releases may never arrive.
    bool cancel_pointer(bool buttons_lost = false) {
        const auto alive = alive_;
        pointer_.cancel(modifiers(SDL_GetModState()), buttons_lost);
        if (!*alive) return false;
        SDL_CaptureMouse(false);
        needs_repaint_ = true;
        return true;
    }

    bool pointer_down(const SDL_MouseButtonEvent& event) {
        const auto alive = alive_;
        const Point point = window_to_root(event.x, event.y);
        if (pointer_.button() == MouseButton::none) hover_cursor_.set_pointer(point);
        const bool captured = pointer_.press(point, mouse_button(event.button),
                                             modifiers(SDL_GetModState()), event.clicks);
        if (!*alive) return false;
        if (captured) SDL_CaptureMouse(true);
        needs_repaint_ = true;
        return true;
    }

    bool pointer_up(const SDL_MouseButtonEvent& event) {
        const auto alive = alive_;
        const bool ended = pointer_.release(window_to_root(event.x, event.y),
                                            mouse_button(event.button),
                                            modifiers(SDL_GetModState()));
        if (!*alive) return false;
        if (ended) SDL_CaptureMouse(false);
        needs_repaint_ = true;
        return true;
    }

    void publish_cursor() {
        const auto style = hover_cursor_.poll(root_);
        if (!style) return;
        if (*style == View::CursorStyle::invisible) {
            SDL_HideCursor();
            return;
        }
        SDL_ShowCursor();
        SDL_SystemCursor shape = SDL_SYSTEM_CURSOR_DEFAULT;
        switch (*style) {
            case View::CursorStyle::pointer: shape = SDL_SYSTEM_CURSOR_POINTER; break;
            case View::CursorStyle::crosshair: shape = SDL_SYSTEM_CURSOR_CROSSHAIR; break;
            case View::CursorStyle::text: shape = SDL_SYSTEM_CURSOR_TEXT; break;
            case View::CursorStyle::grab: case View::CursorStyle::grabbing:
            case View::CursorStyle::multi_directional_resize: shape = SDL_SYSTEM_CURSOR_MOVE; break;
            case View::CursorStyle::not_allowed: shape = SDL_SYSTEM_CURSOR_NOT_ALLOWED; break;
            case View::CursorStyle::horizontal_resize: shape = SDL_SYSTEM_CURSOR_EW_RESIZE; break;
            case View::CursorStyle::vertical_resize: shape = SDL_SYSTEM_CURSOR_NS_RESIZE; break;
            case View::CursorStyle::top_left_resize: case View::CursorStyle::bottom_right_resize:
                shape = SDL_SYSTEM_CURSOR_NWSE_RESIZE; break;
            case View::CursorStyle::top_right_resize: case View::CursorStyle::bottom_left_resize:
                shape = SDL_SYSTEM_CURSOR_NESW_RESIZE; break;
            default: break;
        }
        if (auto* next = SDL_CreateSystemCursor(shape)) {
            SDL_SetCursor(next);
            if (cursor_) SDL_DestroyCursor(cursor_);
            cursor_ = next;
        }
    }

    struct DispatcherQueueState {
        mutable std::mutex mutex;
        std::deque<events::Task> tasks;
        bool accepting = true;
    };

    std::shared_ptr<DispatcherQueueState> dispatcher_queue_;
    events::MainThreadDispatcher::Token dispatcher_token_ = 0;

    // Map SDL window coordinates → root-view coordinates. The single chokepoint
    // for all drop-event coords. render_frame() lays the root tree out at the
    // full window size with no design-viewport / HiDPI scale, so this is identity
    // today. When the SDL host gains a design-viewport or per-monitor scale
    // (W8/L9 HiDPI), apply that inverse transform HERE — and route mouse events
    // through the same helper — so drops keep landing under the cursor.
    // How the root view sits in the window: window = root * scale + (tx, ty).
    // The identity unless a design viewport is set, in which case the root is
    // scaled uniformly to fit and centred (letterboxed).
    struct ViewportTransform {
        float scale = 1.0f;
        float tx = 0.0f;
        float ty = 0.0f;
    };

    ViewportTransform viewport_transform() const {
        if (design_width_ > 0.0f && design_height_ > 0.0f && window_) {
            int w = 0, h = 0;
            SDL_GetWindowSize(window_, &w, &h);
            const float scale = std::min(static_cast<float>(w) / design_width_,
                                         static_cast<float>(h) / design_height_);
            if (scale > 0.0f)
                return {scale, (w - design_width_ * scale) * 0.5f,
                        (h - design_height_ * scale) * 0.5f};
        }
        return {};
    }

    Point window_to_root(float window_x, float window_y) const {
        const ViewportTransform t = viewport_transform();
        return {(window_x - t.tx) / t.scale, (window_y - t.ty) / t.scale};
    }

    void register_dispatcher() {
        shutdown_dispatcher();

        auto queue = std::make_shared<DispatcherQueueState>();
        auto loop_thread_id = std::this_thread::get_id();
        auto token = events::MainThreadDispatcher::register_backend({
            [queue](events::Task task) {
                if (!task)
                    return false;
                std::lock_guard lock(queue->mutex);
                if (!queue->accepting)
                    return false;
                queue->tasks.push_back(std::move(task));
                return true;
            },
            [loop_thread_id] {
                return std::this_thread::get_id() == loop_thread_id;
            },
        });

        dispatcher_queue_ = std::move(queue);
        dispatcher_token_ = token;
    }

    void drain_dispatcher_tasks() {
        if (!dispatcher_queue_)
            return;

        std::deque<events::Task> tasks;
        {
            std::lock_guard lock(dispatcher_queue_->mutex);
            tasks.swap(dispatcher_queue_->tasks);
        }

        while (!tasks.empty()) {
            auto task = std::move(tasks.front());
            tasks.pop_front();
            if (task)
                task();
        }
    }

    void shutdown_dispatcher() {
        events::MainThreadDispatcher::unregister_backend(dispatcher_token_);
        dispatcher_token_ = 0;

        if (!dispatcher_queue_)
            return;

        {
            std::lock_guard lock(dispatcher_queue_->mutex);
            dispatcher_queue_->accepting = false;
        }
        drain_dispatcher_tasks();
        dispatcher_queue_.reset();
    }

    struct PaintDimensions {
        int width = 0;
        int height = 0;
        int pixel_width = 0;
        int pixel_height = 0;
    };

    PaintDimensions paint_dimensions() const {
        PaintDimensions size;
        SDL_GetWindowSize(window_, &size.width, &size.height);
        SDL_GetWindowSizeInPixels(window_, &size.pixel_width, &size.pixel_height);
        if (size.pixel_width <= 0 || size.pixel_height <= 0) {
            size.pixel_width = size.width;
            size.pixel_height = size.height;
        }
        return size;
    }

    struct PaintViewport {
        float sx = 1.0f;
        float sy = 1.0f;
        float tx = 0.0f;
        float ty = 0.0f;
    };

    PaintViewport paint_viewport(PaintDimensions size) const {
        const auto [w, h, pixel_w, pixel_h] = size;
        if (design_width_ > 0.0f && design_height_ > 0.0f) {
            const float scale = std::min(pixel_w / design_width_, pixel_h / design_height_);
            return {scale, scale, (pixel_w - design_width_ * scale) * 0.5f,
                    (pixel_h - design_height_ * scale) * 0.5f};
        }
        if (w > 0 && h > 0)
            return {static_cast<float>(pixel_w) / w, static_cast<float>(pixel_h) / h};
        return {};
    }

    void render_frame() {
        if (!renderer_) return;
        PULP_TRACE_SCOPE_NAMED("render", "sdl_render_frame");

        // SDL_GetWindowSize reports logical coordinates.  With
        // SDL_WINDOW_HIGH_PIXEL_DENSITY (and especially Windows per-monitor
        // DPI scaling) the renderer target is larger in physical pixels.
        // Using the logical size for the Skia surface makes Windows scale the
        // already-rendered image a second time, so a fitted editor is cropped
        // at the right/bottom edge.  Keep layout/input in logical units, but
        // allocate and paint the surface in the actual pixel dimensions.
        const auto dimensions = paint_dimensions();
        const auto [w, h, pixel_w, pixel_h] = dimensions;

        // Use SDL renderer for basic clearing and present
        SDL_SetRenderDrawColor(renderer_, 30, 30, 46, 255);
        SDL_RenderClear(renderer_);

#ifdef PULP_HAS_SKIA
        // SDL is the Windows/Linux window and input transport.  Paint the real
        // view tree into a CPU Skia surface, then upload those pixels to an SDL
        // streaming texture.  RecordingCanvas is useful for tests, but it only
        // records commands; using it here made the standalone show a blue
        // diagnostic rectangle while the actual editor remained invisible.
        const auto image_info =
            SkImageInfo::Make(pixel_w, pixel_h, kBGRA_8888_SkColorType, kPremul_SkAlphaType);
        auto surface = SkSurfaces::Raster(image_info);
        if (!surface) {
            SDL_SetRenderDrawColor(renderer_, 30, 30, 46, 255);
            SDL_RenderClear(renderer_);
            SDL_RenderPresent(renderer_);
            return;
        }
        auto* skia = surface->getCanvas();
        const bool fitted = design_width_ > 0.0f && design_height_ > 0.0f;
        const auto viewport = paint_viewport(dimensions);
        skia->save();
        skia->translate(viewport.tx, viewport.ty);
        skia->scale(viewport.sx, viewport.sy);
        {
            canvas::SkiaCanvas skia_canvas(skia);
            PULP_TRACE_SCOPE_NAMED("layout", "sdl_layout_and_paint");
            root_.set_bounds({0, 0, fitted ? design_width_ : static_cast<float>(w),
                              fitted ? design_height_ : static_cast<float>(h)});
            root_.layout_children();
            root_.paint_all(skia_canvas);
        }
        skia->restore();
        SkPixmap pixmap;
        if (!surface->peekPixels(&pixmap)) {
            SDL_RenderPresent(renderer_);
            return;
        }

        if (!texture_ || texture_width_ != pixel_w || texture_height_ != pixel_h) {
            if (texture_)
                SDL_DestroyTexture(texture_);
            texture_ = SDL_CreateTexture(renderer_, SDL_PIXELFORMAT_BGRA32,
                                         SDL_TEXTUREACCESS_STREAMING, pixel_w, pixel_h);
            texture_width_ = pixel_w;
            texture_height_ = pixel_h;
        }
        if (texture_) {
            PULP_TRACE_SCOPE_NAMED("render", "sdl_texture_upload");
            SDL_UpdateTexture(texture_, nullptr, pixmap.addr(),
                              static_cast<int>(pixmap.rowBytes()));
            SDL_RenderTexture(renderer_, texture_, nullptr, nullptr);
        }
#else
        canvas::RecordingCanvas recording_canvas;
        root_.set_bounds({0, 0, static_cast<float>(w), static_cast<float>(h)});
        root_.layout_children();
        root_.paint_all(recording_canvas);
        SDL_FRect rect = {10, 10, 100, 20};
        SDL_SetRenderDrawColor(renderer_, 100, 180, 250, 255);
        SDL_RenderFillRect(renderer_, &rect);
#endif

        SDL_RenderPresent(renderer_);
    }

#ifdef PULP_HAS_SKIA
    SDL_Texture* texture_ = nullptr;
    int texture_width_ = 0;
    int texture_height_ = 0;
#endif
    float fixed_aspect_ratio_ = 0.0f;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
};

std::unique_ptr<SdlWindowHost> SdlWindowHost::create(View& root, Options options) {
    return std::make_unique<SdlWindowHostImpl>(root, std::move(options));
}

} // namespace vellum::view

#else // !PULP_HAS_SDL3

namespace vellum::view {

std::unique_ptr<SdlWindowHost> SdlWindowHost::create(View&, Options) {
    return nullptr;
}

} // namespace vellum::view

#endif
