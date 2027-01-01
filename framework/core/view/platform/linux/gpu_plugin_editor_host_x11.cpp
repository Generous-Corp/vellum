#include <vellum/runtime/log.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/click_counter.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/host_window_scale.hpp>
#include <vellum/view/hover_cursor.hpp>
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/window_host.hpp>
#include <vellum/render/gpu_loss.hpp>
#include <vellum/render/gpu_pass.hpp>
#include <vellum/render/gpu_proc_installer.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/skia_surface.hpp>
#include "include/core/SkMilestone.h"

#include "../host_test_faults.hpp"

#include <X11/XKBlib.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>

#include "x11_cursor.hpp"
#include "x11_display_scale.hpp"
#include "x11_resize_echo.hpp"
#include "x11_screen_reader.hpp"
#include "x11_text_input.hpp"

#include <algorithm>
#include <array>
#include <atomic>
#include <bitset>
#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <utility>

namespace vellum::view::detail {
namespace {

// Ignores X errors on the editor's own connection, and passes on any other.
// The DAW may destroy its window, and the editor's inside it, at any time, and
// Xlib's default handler ends the whole process. Xlib reports an error only
// from a call on the connection it belongs to, so every member that makes such
// a call holds one of these. It may outlive the host: it never uses the
// connection.
//
// Each plug-in binary in the process has its own copy of this class, and their
// guards nest when one editor's callback runs another's code. An error is
// passed on to the handler this copy's outermost guard replaced. The one an
// inner guard replaced may be another copy's, which would send it back here.
class IgnoreXErrors {
public:
    explicit IgnoreXErrors(Display* display) : display_(display), outer_(innermost) {
        innermost = this;
        previous_ = XSetErrorHandler(&IgnoreXErrors::handle);
        if (!outer_ && previous_ != &IgnoreXErrors::handle) others = previous_;
    }
    ~IgnoreXErrors() {
        XSetErrorHandler(previous_);
        innermost = outer_;
    }
    IgnoreXErrors(const IgnoreXErrors&) = delete;
    IgnoreXErrors& operator=(const IgnoreXErrors&) = delete;

private:
    static int handle(Display* display, XErrorEvent* error) {
        XErrorHandler pass_on = &IgnoreXErrors::handle;
        for (const auto* guard = innermost; guard; guard = guard->outer_) {
            if (guard->display_ == display) return 0;
            pass_on = guard->previous_;
        }
        // Without a guard on this thread, or under another thread's.
        if (pass_on == &IgnoreXErrors::handle) pass_on = others;
        if (!pass_on || passing_on) return 0;
        passing_on = true;
        const int result = pass_on(display, error);
        passing_on = false;
        return result;
    }

    // Handlers of two threads can still name each other; then the error ends here.
    static thread_local bool passing_on;
    static thread_local IgnoreXErrors* innermost;
    static std::atomic<XErrorHandler> others;
    Display* display_;
    IgnoreXErrors* outer_;
    XErrorHandler previous_;
};
thread_local bool IgnoreXErrors::passing_on = false;
thread_local IgnoreXErrors* IgnoreXErrors::innermost = nullptr;
std::atomic<XErrorHandler> IgnoreXErrors::others{nullptr};

uint16_t modifiers_from(unsigned state) {
    uint16_t result = kModNone;
    if (state & ShiftMask) result |= kModShift;
    if (state & ControlMask) result |= kModCtrl;
    if (state & Mod1Mask) result |= kModAlt;
    if (state & Mod4Mask) result |= kModMeta;
    return result;
}

std::uint8_t held_buttons_from(unsigned state) {
    std::uint8_t mask = 0;
    if (state & Button1Mask) mask |= HostPointerSession::button_bit(MouseButton::left);
    if (state & Button2Mask) mask |= HostPointerSession::button_bit(MouseButton::middle);
    if (state & Button3Mask) mask |= HostPointerSession::button_bit(MouseButton::right);
    return mask;
}

MouseButton button_from(unsigned button) {
    switch (button) {
        case Button1: return MouseButton::left;
        case Button2: return MouseButton::middle;
        case Button3: return MouseButton::right;
        default: return MouseButton::none;
    }
}

// What the user does to the window. A detached editor hears none of it.
constexpr long kInputEvents = KeyPressMask | KeyReleaseMask | ButtonPressMask | ButtonReleaseMask |
                              PointerMotionMask | EnterWindowMask | LeaveWindowMask |
                              FocusChangeMask;

bool is_input(int type) {
    switch (type) {
        case KeyPress: case KeyRelease: case ButtonPress: case ButtonRelease:
        case MotionNotify: case EnterNotify: case LeaveNotify: case FocusIn: case FocusOut:
            return true;
        default:
            return false;
    }
}

// Buttons 4 to 7 are one wheel line up, down, left and right.
bool is_wheel(unsigned button) { return button >= 4 && button <= 7; }

class X11PluginViewHost final : public PluginViewHost {
    // Says whether the editor is still open and attached as it is now. Every
    // callback may destroy, detach or move it, and what the caller was doing
    // ends with that.
    // Stands first, because its type is known only after its body.
    auto still_here() const {
        return [this, alive = pointer_.alive_token(), attachment = attachment_] {
            return *alive && attachment_ == attachment;
        };
    }

public:
    X11PluginViewHost(View& root, const Options& options)
        : root_(root), owns_keyboard_(options.keyboard == Options::Keyboard::owned),
          dimensions_(x11_logical_size(options.size.width, 1.0f),
                      x11_logical_size(options.size.height, 1.0f), 1.0f), background_rgb_(options.background_rgb),
          vsync_(options.present_policy == PresentPolicy::vsync) {
        if (root_.frame_clock() == nullptr) root_.set_frame_clock(&frame_clock_);
        mark_gpu_surface_pending();
        display_ = XOpenDisplay(nullptr);
        if (!display_) {
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }

        const IgnoreXErrors ignore(display_);
        desktop_scale_.open(display_);
        dimensions_.set_scale(desktop_scale_.read(display_));
        dimensions_.set_logical_size(x11_logical_size(options.size.width, dimensions_.scale()),
                                     x11_logical_size(options.size.height, dimensions_.scale()));
        window_ = XCreateSimpleWindow(display_, DefaultRootWindow(display_), 0, 0,
                                      dimensions_.native_width(), dimensions_.native_height(), 0, 0, background_rgb_);
        if (!window_) {
            desktop_scale_.close(display_);
            XCloseDisplay(display_);
            display_ = nullptr;
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }
        select_events(/*keys=*/false);
        // A held key then repeats its press only, so a release is a real one.
        XkbSetDetectableAutoRepeat(display_, True, nullptr);
        XSetWindowBackground(display_, window_, background_rgb_);

        start_gpu();
    }

    ~X11PluginViewHost() override {
        screen_reader_.close();
        if (root_.frame_clock() == &frame_clock_) root_.set_frame_clock(nullptr);
#if SK_MILESTONE >= 160
        retry_.cancel();
#endif
        const IgnoreXErrors ignore(display_);
        if (display_ && window_) {
            return_keyboard();
            text_input_.close();
            XUnmapWindow(display_, window_);
            XDestroyWindow(display_, window_);
            XSync(display_, False);
        }
        invalidate_gpu_surface();
        gpu_device_ = {};
        skia_.reset();
        gpu_.reset();
        if (display_) {
            desktop_scale_.close(display_);
            XCloseDisplay(display_);
        }
    }

    NativeViewHandle native_handle() override {
        return reinterpret_cast<void*>(static_cast<uintptr_t>(window_));
    }

    // Fails, with is_attached() false, when the parent is gone or the DAW has
    // destroyed this window: its surface went with it, so the editor needs a
    // new host.
    void attach_to_parent(NativeViewHandle parent) override {
        attached_ = false;
        ++attachment_;
        screen_reader_.close();  // it connects again in the new place
        const Window parent_window = static_cast<Window>(reinterpret_cast<uintptr_t>(parent));
        const IgnoreXErrors ignore(display_);
        leave_parent();
        if (display_ && window_ && parent_window)
            XReparentWindow(display_, window_, parent_window, 0, 0);
        if (parent_of_window() != parent_window || !parent_window) {
            runtime::log_error("Linux plug-in editor: not attached, because {}",
                               parent_window ? "the DAW's window or the editor's own is gone"
                                             : "the DAW gave no window");
            if (display_ && window_) {
                keyboard_gone();
                XUnmapWindow(display_, window_);
            }
            return;
        }
        // A move without a detach hid the window, and that took the keyboard.
        keyboard_gone();
        drop_queued_input();
        ticked_focus_ = nullptr;
        XMapWindow(display_, window_);
        if (owns_keyboard_) {
            attached_parent_ = parent_window;
            XSelectInput(display_, parent_window,
                         desktop_scale_.events_for(parent_window, FocusChangeMask | StructureNotifyMask));
        }
        XFlush(display_);
        attached_ = true;
        hidden_ = false;
        if (owns_keyboard_) take_keyboard(CurrentTime, May::when_active);
        if (!try_given_up_gpu_again()) return;
        repaint();
    }

    bool is_attached() const noexcept override { return attached_; }

    void detach() override {
#if SK_MILESTONE >= 160
        retry_.cancel();
#endif
        if (!display_ || !window_ || !attached_) return;
        const IgnoreXErrors ignore(display_);
        // First, so that a handler this ends hears nothing more either.
        attached_ = false;
        ++attachment_;
        screen_reader_.close();
        if (!release_key_focus() || !abandon_input()) return;
        return_keyboard();
        keyboard_gone();  // also when the DAW gave it to this window itself
        leave_parent();
        XUnmapWindow(display_, window_);
        XReparentWindow(display_, window_, DefaultRootWindow(display_), 0, 0);
        // What is still queued was meant for the editor as it was.
        drop_queued_input();
        // No later tick is certain, so this waits for the last frame.
        if (skia_ && !gpu_lost()) skia_->wait_for_submitted_work();
        became_hidden();
        // The time until the next attach is not animation time.
        frame_pump_.suspend();
        ticked_ = false;
    }

    // The next tick paints. Until the plug-in's timer has started ticking, an
    // Expose event carries the request to the next pump instead.
    void repaint() override {
        needs_repaint_ = true;
        if (ticked_ || !display_ || !window_) return;
        const IgnoreXErrors ignore(display_);
        XClearArea(display_, window_, 0, 0, 0, 0, True);
    }

    void set_size(uint32_t width, uint32_t height) override {
        const IgnoreXErrors ignore(display_);
        dimensions_.set_logical_size(x11_logical_size(width, dimensions_.scale()),
                                     x11_logical_size(height, dimensions_.scale()));
        apply_native_size();
        const auto here = still_here();
        if (!try_given_up_gpu_again() || !here()) return;
        resize_surfaces();
        repaint();
    }

    Size get_size() const override { return {dimensions_.width(), dimensions_.height()}; }

    void set_design_viewport(float width, float height) override {
        design_width_ = width;
        design_height_ = height;
        root_.set_bounds(has_design_viewport()
            ? Rect{0, 0, design_width_, design_height_}
            : Rect{0, 0, static_cast<float>(dimensions_.width()), static_cast<float>(dimensions_.height())});
        root_.layout_children_if_needed();
        repaint();
    }

    void set_design_viewport_top_align(bool top_align) override {
        design_top_align_ = top_align;
        repaint();
    }

    Point window_to_root_point(Point point) const override {
        return WindowHost::design_viewport_window_to_root(
            point, dimensions_.width(), dimensions_.height(), design_width_, design_height_, design_top_align_);
    }

    bool design_viewport_transform(float& sx, float& sy, float& tx, float& ty) const override {
        return WindowHost::compute_design_viewport_transform(
            dimensions_.width(), dimensions_.height(), design_width_, design_height_, sx, sy, tx, ty,
            design_top_align_);
    }

    bool is_gpu_backed() const override { return gpu_ready_; }
    render::GpuSurface* gpu_surface() const override { return gpu_.get(); }
    bool present_first_frame() override { return paint(); }

    GpuCacheUsage gpu_cache_usage() const override {
        if (!skia_) return {};
        const auto bytes = skia_->gpu_cache_bytes();
        return {bytes.budgeted, bytes.purgeable};
    }

    void release_gpu_caches() override {
        if (skia_) skia_->trim_gpu_resources(render::SkiaSurface::TrimLevel::everything());
    }

    void set_scale_factor(float scale) override {
        if (!valid_x11_scale(scale)) return;
        scale_from_caller_ = true;
        apply_scale(scale);
    }

    float scale_factor() const override { return dimensions_.scale(); }

    void set_idle_callback(std::function<void()> callback) override {
        idle_callback_ = std::move(callback);
    }

    // One tick of the plug-in's UI timer: input, the scripted idle work, the
    // clock and its animations, then at most one frame. Each step may destroy
    // or detach this host.
    void advance_frame(double timestamp_seconds) override {
        release_hidden_caches();
        // A timer may still be queued when the editor is removed.
        if (!display_ || !attached_) return;
        const auto alive = pointer_.alive_token();
        const auto still_open = [&] { return *alive && attached_; };
        ticked_ = true;
        if (!drain_x_events() || !still_open()) return;
        look_whether_hidden(timestamp_seconds);
        // An editor that shows nothing new has to notice a lost GPU as well.
        if (gpu_lost()) needs_repaint_ = true;
        if (should_dispatch_host_frame(frame_pump_, needs_repaint_, wants_ticks(),
                                       static_cast<bool>(idle_callback_))) {
            if (const auto idle = idle_callback_) idle();
            if (!still_open()) return;
            const auto tick = begin_host_frame(&root_, frame_clock_, frame_pump_,
                                               timestamp_seconds, needs_repaint_);
            if (!still_open()) return;
            if (tick.should_render) advance_host_frame(&root_, frame_clock_, tick.dt);
            if (!still_open()) return;
            // A subscriber that shows nothing new keeps the ticks, not the frames.
            if (host_frame_composites(tick, needs_repaint_) && !hidden_) paint();
            if (!still_open()) return;
            animating_ = tick.animating;
        }
        retry_failed_frame();
        if (still_open()) serve_screen_reader();
    }

    void pump_x_events() override {
        if (!display_ || !drain_x_events()) return;
        const auto alive = pointer_.alive_token();
        if (attached_ && needs_repaint_ && !hidden_) paint();
        if (*alive) retry_failed_frame();
    }

    void set_resize_callback(std::function<void(uint32_t, uint32_t)> callback) override {
        resize_callback_ = std::move(callback);
    }

private:
    // When the editor may take the keyboard: always answers a click, and
    // everything else must leave another application's keyboard alone.
    enum class May { always, when_active };

    // A key press whose callbacks have not returned. A release that comes
    // meanwhile waits here, because it goes where the press goes.
    struct UndecidedPress {
        std::optional<XKeyEvent> release;
    };

    // Handles every queued X event without painting. Widget, script and resize
    // callbacks may destroy this host, and then this returns false. The pointer
    // session goes with the host, so its token says so.
    bool drain_x_events() {
        const IgnoreXErrors ignore(display_);
        const auto alive = pointer_.alive_token();
        while (XPending(display_)) {
            XEvent event{};
            XNextEvent(display_, &event);
            if (desktop_scale_.changed(event)) {
                if (!scale_from_caller_ && !apply_scale(desktop_scale_.read(display_))) return false;
                continue;
            }
            // A callback may have detached the editor with more input queued.
            if (!attached_ && is_input(event.type)) continue;
            // Read first: Xlib clears the key code of a press that ends a letter.
            const std::size_t pressed = event.type == KeyPress ? key_index(event.xkey) : 0;
            if (XFilterEvent(&event, None)) {
                // The input method has the press, so its release is no key of
                // the DAW's either. It may still hand the press back.
                if (event.type == KeyPress) composing_keys_[pressed] = true;
                continue;
            }
            if (event.type == MappingNotify) {
                XRefreshKeyboardMapping(&event.xmapping);
                continue;
            }
            if (event.xany.window != window_) {
                if (!attached_ || event.xany.window != attached_parent_) continue;
                // An application window gets the keyboard back from the window
                // manager, and its editor takes it from there. By now another
                // application may have it.
                if (event.type == FocusIn && event.xfocus.detail != NotifyInferior &&
                    event.xfocus.detail != NotifyPointer)
                    take_keyboard(CurrentTime, May::when_active);
                else if (event.type == UnmapNotify) unmapped_ = true;
                continue;
            }
            if (event.type == Expose) {
                hidden_ = false;
                unmapped_ = false;
                take_keyboard_back();
                needs_repaint_ = true;  // one frame per pump, after all its input
            } else if (event.type == ConfigureNotify) {
                // An echo of an earlier set_size() must not undo a later one.
                if (resize_echo_.is_stale(event.xconfigure.serial)) continue;
                const auto width = static_cast<uint32_t>(std::max(0, event.xconfigure.width));
                const auto height = static_cast<uint32_t>(std::max(0, event.xconfigure.height));
                const auto change = dimensions_.note_native_size(width, height);
                if (change.native) {
                    const auto here = still_here();
                    // Detached, it only keeps the size: nobody listens.
                    if (attached_ && (!try_given_up_gpu_again() || !here())) return false;
                    resize_surfaces();
                    // A copy, because the callback may destroy the host.
                    const auto resized = resize_callback_;
                    if (change.logical && resized && attached_)
                        resized(dimensions_.width(), dimensions_.height());
                    if (!here()) return false;
                }
            } else if (event.type == UnmapNotify) {
                next_look_ = 0.0;  // hidden, or only moved to another parent
                unmapped_ = true;
            } else if (event.type == DestroyNotify) {
                window_destroyed();
            } else {
                handle_input(event);
            }
            if (!*alive) return false;
        }
        // Content may have moved under a still pointer.
        const bool hover_changed = attached_ && reevaluate_stationary_hover(root_);
        if (!*alive) return false;
        // A timer or script may have moved the focus or closed an overlay.
        sync_keyboard_from_tick();
        if (hover_changed) needs_repaint_ = true;
        // A resize or a new design size puts another view under a still pointer.
        if (hover_cursor_.has_pointer()) hover_cursor_.set_pointer(root_point(hover_x_, hover_y_));
        if (window_)
            if (const auto style = hover_cursor_.poll(root_)) cursor_.show(display_, window_, *style);
        return true;
    }

    // X sends this window no event when the DAW hides a window around it, so a
    // tick asks, once a second.
    void look_whether_hidden(double now) {
        if (now < next_look_ && next_look_ - now <= 1.0) return;
        next_look_ = now + 1.0;
        const IgnoreXErrors ignore(display_);
        XWindowAttributes seen{};
        if (!XGetWindowAttributes(display_, window_, &seen)) return;
        const bool was_hidden = std::exchange(hidden_, seen.map_state != IsViewable);
        if (hidden_ && !was_hidden) became_hidden();
        if (!hidden_ && was_hidden) needs_repaint_ = true;
        if (!hidden_) take_keyboard_back();
    }

    // A hidden editor paints nothing, so its caches would only hold memory. The
    // surfaces stay, and the window's next Expose paints again.
    void became_hidden() {
        caches_unwanted_ = true;
        release_hidden_caches();
    }

    // What the GPU still draws with cannot be freed, and hiding must not make
    // the DAW wait. So later ticks go on until no frame is left.
    void release_hidden_caches() {
        if (!caches_unwanted_) return;
        caches_unwanted_ = false;
        if (!skia_ || gpu_lost()) return;
        // Asked first: a frame that ends during the release can leave some behind.
        caches_unwanted_ = skia_->gpu_frames_in_flight() > 0;
        release_gpu_caches();
    }

    Point root_point(int x, int y) const {
        return window_to_root_point(dimensions_.to_logical(x, y));
    }

    // Any delivery below may end this attachment, so what follows one checks.
    void handle_input(XEvent& event) {
        const auto here = still_here();
        switch (event.type) {
            case ButtonPress:
                button_down(event.xbutton);
                // Scrolling is no reason to take the keyboard. The end of the
                // pump gives it back when a scroll closed what needed it.
                if (is_wheel(event.xbutton.button) || !here()) break;
                sync_keyboard(event.xbutton.time, May::always);
                pressed_with_focus_ = focused_window();
                break;
            case ButtonRelease:
                pointer_.release(root_point(event.xbutton.x, event.xbutton.y),
                                 button_from(event.xbutton.button),
                                 modifiers_from(event.xbutton.state));
                // A drag that ends outside the window gets no leave event.
                if (here() && !pointer_.any_held() && !inside(event.xbutton.x, event.xbutton.y))
                    pointer_left();
                if (is_wheel(event.xbutton.button) || !here()) break;
                // The click may have switched to another application since.
                sync_keyboard(event.xbutton.time, pressed_with_focus_ == focused_window()
                                                      ? May::always : May::when_active);
                break;
            case MotionNotify:
                pointer_at(event.xmotion.x, event.xmotion.y);
                pointer_.motion(root_point(event.xmotion.x, event.xmotion.y),
                                modifiers_from(event.xmotion.state),
                                held_buttons_from(event.xmotion.state));
                break;
            case EnterNotify:
                pointer_at(event.xcrossing.x, event.xcrossing.y);
                pointer_.motion(root_point(event.xcrossing.x, event.xcrossing.y),
                                modifiers_from(event.xcrossing.state),
                                held_buttons_from(event.xcrossing.state));
                break;
            case LeaveNotify:
                // While a button is held the X server keeps sending its motion
                // and release here, wherever the pointer is.
                if (!pointer_.any_held()) pointer_left();
                break;
            case KeyPress:
            case KeyRelease:
                key_event(event.xkey);
                break;
            case FocusIn:
                // The DAW may hand the editor the keyboard itself.
                if (event.xfocus.detail != NotifyPointer && has_keyboard()) {
                    select_events(true);
                    sync_text_input();
                }
                break;
            case FocusOut:
                // A grab is not a loss, and neither is giving the keyboard back.
                // NotifyPointer is the focus moving between the DAW's windows
                // while the pointer is over this one.
                if (event.xfocus.mode == NotifyGrab || event.xfocus.mode == NotifyUngrab ||
                    event.xfocus.detail == NotifyPointer ||
                    event.xfocus.serial == returned_focus_serial_ || has_keyboard())
                    break;
                keyboard_gone();
                // Hiding the editor took it, and showing it gives it back.
                lost_by_hiding_ = owns_keyboard_ && (unmapped_ || !is_viewable());
                // The DAW took the keyboard: a field that kept the focus would
                // take it straight back. An application's field keeps it.
                if (owns_keyboard_ || release_key_focus()) abandon_input();
                break;
            default:
                break;
        }
    }

    bool inside(int x, int y) const {
        return x >= 0 && y >= 0 && x < static_cast<int>(dimensions_.native_width()) &&
               y < static_cast<int>(dimensions_.native_height());
    }

    void pointer_at(int x, int y) {
        hover_x_ = x;
        hover_y_ = y;
        hover_cursor_.set_pointer(root_point(x, y));
    }

    void pointer_left() {
        hover_cursor_.clear_pointer();
        cursor_.clear(display_, window_);
        deliver_hover_move(root_, {-1.0f, -1.0f}, kModNone);
    }

    // The DAW destroyed its window, and this one with it, before the editor.
    void window_destroyed() {
        screen_reader_.close();
        window_ = None;
        attached_parent_ = None;
        attached_ = false;
        ++attachment_;
        frame_pump_.suspend();
        ticked_ = false;
        keyboard_borrowed_ = false;
        keys_selected_ = false;
        text_input_.close();
        forget_keys();
#if SK_MILESTONE >= 160
        retry_.cancel();
#endif
        gpu_given_up_ = false;
        if (release_gpu(GpuSurfaceState::unavailable)) abandon_input();
    }

    // The key events are the DAW's unless this window has the keyboard: a
    // window that selects them takes them from the DAW whenever the pointer is
    // over it.
    void select_events(bool keys) {
        keys_selected_ = keys;
        XSelectInput(display_, window_,
                     ExposureMask | StructureNotifyMask | ButtonPressMask | ButtonReleaseMask |
                         PointerMotionMask | EnterWindowMask | LeaveWindowMask | FocusChangeMask |
                         text_input_.event_mask() |
                         (keys ? KeyPressMask | KeyReleaseMask : NoEventMask));
    }

    // Closes an open dropdown and ends any press, when no release may arrive.
    // Returns false when a callback ended this attachment.
    bool abandon_input() {
        const auto here = still_here();
        ComboBox::close_active_popup(root_);
        if (here()) pointer_.cancel(kModNone, /*buttons_lost=*/true);
        return here();
    }

    void button_down(const XButtonEvent& event) {
        const Point point = root_point(event.x, event.y);
        const uint16_t modifiers = modifiers_from(event.state);
        if (is_wheel(event.button)) {
            const float step = event.button % 2 == 0 ? -1.0f : 1.0f;
            const bool vertical = event.button <= 5;
            deliver_mouse_wheel(root_, point, vertical ? 0.0f : step, vertical ? step : 0.0f,
                                WheelAttributes{modifiers, /*precise=*/false}, WheelHost{});
            return;
        }
        const MouseButton button = button_from(event.button);
        if (button == MouseButton::none) return;
        // X has no double-click setting; toolkits use about these limits.
        const int clicks = clicks_.press(button, static_cast<std::uint32_t>(event.time), event.x,
                                         event.y, {500, 4, 4});
        pointer_.press(point, button, modifiers, clicks);
    }

    // The view that takes keys on its own: a text field, or an open list.
    View* key_focus() const {
        View* focus = plugin_key_focus(root_);
        return focus && (focus->accepts_text_input() || focus->accepts_navigation_input())
                   ? focus : nullptr;
    }

    // The keyboard belongs to the plug-in's host. The editor borrows it only
    // while a text field, a dropdown or an overlay needs it, and hands on every
    // key they decline. An application's editor keeps it.
    void sync_keyboard(Time time, May may) {
        if (!owns_keyboard_ && !key_focus() && !root_overlay_owns_keyboard(root_)) {
            // The key that closed it is still down: the DAW never saw its
            // press, so its release ends here too.
            if (taken_keys_are_up()) return_keyboard();
        } else {
            take_keyboard(time, may);
        }
        sync_text_input();
    }

    // Without an input event the editor takes the keyboard once for each view a
    // timer or script focuses, and never from another application.
    void sync_keyboard_from_tick() {
        View* const focus = key_focus();
        const bool new_focus = focus && focus != ticked_focus_;
        ticked_focus_ = focus;
        if (!attached_) return;
        if (keyboard_borrowed_ || new_focus) sync_keyboard(CurrentTime, May::when_active);
        else sync_text_input();
    }

    void take_keyboard(Time time, May may) {
        if (keyboard_borrowed_ || !attached_ || (may == May::when_active && !daw_is_active()))
            return;
        XGetInputFocus(display_, &previous_focus_, &previous_revert_);
        if (previous_focus_ == window_) return;
        select_events(true);
        XSetInputFocus(display_, window_, RevertToParent, time);
        keyboard_borrowed_ = has_keyboard();
        if (keyboard_borrowed_) lost_by_hiding_ = false;
        else select_events(false);  // the DAW's window is not shown yet
    }

    // An application's editor that was hidden and is shown again. The X server
    // left the keyboard with a window around it. If the application has moved
    // it elsewhere since, it stays there.
    void take_keyboard_back() {
        if (!lost_by_hiding_ || !attached_ || !is_viewable() || !daw_is_active()) return;
        lost_by_hiding_ = false;
        if (is_around_editor(focused_window())) take_keyboard(CurrentTime, May::when_active);
    }

    // The input method composes only while a text field has the keyboard.
    void sync_text_input() {
        View* const focus = key_focus();
        View* const field = focus && focus->accepts_text_input() ? focus : nullptr;
        if (field != typing_into_) text_input_.reset();
        typing_into_ = field;
        const bool typing = field && keys_selected_;
        if (typing == text_input_.active()) return;
        text_input_.set_active(display_, window_, typing);
        select_events(keys_selected_);
    }

    // Ends typing. Returns false when the view's callback ended this attachment.
    bool release_key_focus() {
        View* const focus = key_focus();
        if (!focus) return true;
        const auto here = still_here();
        focus->release_input_focus();
        focus->on_focus_changed(false);
        return here();
    }

    // The window directly under the screen that holds `window`.
    Window top_level(Window window) const {
        for (;;) {
            Window root = None, parent = None, *children = nullptr;
            unsigned count = 0;
            if (window == None || window == PointerRoot ||
                !XQueryTree(display_, window, &root, &parent, &children, &count))
                return None;
            if (children) XFree(children);
            if (parent == root || parent == None) return window;
            window = parent;
        }
    }

    // Whether the keyboard is somewhere in the window this editor is part of.
    bool daw_is_active() const {
        const Window mine = top_level(window_);
        return mine != None && top_level(focused_window()) == mine;
    }

    Window focused_window() const {
        Window focused = None;
        int revert = 0;
        XGetInputFocus(display_, &focused, &revert);
        return focused;
    }

    // Whether `window` holds the editor's window, directly or not.
    bool is_around_editor(Window window) const {
        if (window == None || window == PointerRoot) return false;
        for (Window at = parent_of(window_); at != None; at = parent_of(at))
            if (at == window) return true;
        return false;
    }

    // Whether the window and every one around it are mapped.
    bool is_viewable() const {
        XWindowAttributes seen{};
        return window_ && XGetWindowAttributes(display_, window_, &seen) &&
               seen.map_state == IsViewable;
    }

    // Before the window goes to another parent, or to none.
    void leave_parent() {
        if (attached_parent_)
            XSelectInput(display_, attached_parent_, desktop_scale_.events_for(attached_parent_, NoEventMask));
        attached_parent_ = None;
        unmapped_ = false;
        lost_by_hiding_ = false;
        pressed_with_focus_ = None;
    }

    void drop_queued_input() {
        XSync(display_, False);
        for (XEvent event; XCheckWindowEvent(display_, window_, kInputEvents, &event);) {}
    }

    // Whether no key is down whose press the editor took, or may still take. A
    // window manager's grab can take the release of a key pressed here.
    bool taken_keys_are_up() {
        const auto counts = [this](std::size_t code) {
            return taken_keys_[code] || undecided_[code] != nullptr;
        };
        bool any = false;
        for (std::size_t code = 0; code < taken_keys_.size(); ++code) any = any || counts(code);
        if (!any) return true;
        char down[32] = {};
        XQueryKeymap(display_, down);
        // A release this tick has not read yet still has to end here.
        if (XEventsQueued(display_, QueuedAlready) > 0) return false;
        for (std::size_t code = 0; code < taken_keys_.size(); ++code)
            if (counts(code) && (down[code / 8] >> (code % 8) & 1)) return false;
        return true;
    }

    void return_keyboard() {
        const bool borrowed = keyboard_borrowed_;
        if (!borrowed) return;
        const bool ours = has_keyboard();
        keyboard_gone();
        if (!ours) return;
        returned_focus_serial_ = NextRequest(display_);
        if (owns_keyboard_) XSetInputFocus(display_, parent_of_window(), RevertToParent, CurrentTime);
        else XSetInputFocus(display_, previous_focus_, previous_revert_, CurrentTime);
    }

    void keyboard_gone() {
        keyboard_borrowed_ = false;
        forget_keys();
        select_events(false);
        sync_text_input();
    }

    bool has_keyboard() const { return window_ && focused_window() == window_; }

    Window parent_of_window() const { return parent_of(window_); }

    // None when there is no window, or its owner has destroyed it.
    Window parent_of(Window window) const {
        if (!display_ || !window) return None;
        Window root = None, parent = None, *children = nullptr;
        unsigned count = 0;
        if (XQueryTree(display_, window, &root, &parent, &children, &count) == 0) return None;
        if (children) XFree(children);
        return parent;
    }

    static std::size_t key_index(const XKeyEvent& event) { return event.keycode % 256; }

    void forget_keys() {
        taken_keys_.reset();
        composing_keys_.reset();
        held_keys_.reset();
        undecided_.fill(nullptr);
    }

    // Types what a press means into the focused field. False when it is no text.
    bool type_text(XKeyEvent& event) {
        View* const field = plugin_key_focus(root_);
        if (!field || !field->accepts_text_input()) return false;
        const std::string text = text_input_.text(event);
        if (text.empty()) return false;
        needs_repaint_ = true;
        deliver_text_input(*field, {text});
        return true;
    }

    void key_event(XKeyEvent& event) {
        const bool down = event.type == KeyPress;
        // The input method sends finished text as a press of no key.
        if (event.keycode == 0) {
            if (down) type_text(event);
            return;
        }
        const std::size_t code = key_index(event);
        const bool composed = composing_keys_[code];
        composing_keys_[code] = false;
        if (down) key_down(event, code);
        else if (!composed) key_up(event, code);
    }

    // Repeats and the release go where the press went. A callback may run the
    // pump again, which then handles the keys that follow this one, so nothing
    // here writes down where a press went for a key that has come up meanwhile.
    void key_down(XKeyEvent& event, std::size_t code) {
        // Its press is still with a callback: where a repeat goes is unknown.
        if (undecided_[code]) return;
        const bool repeat = held_keys_[code];
        held_keys_[code] = true;
        if (repeat) {
            if (!taken_keys_[code]) forward_key(event);
            else offer_taken_key(event, true);
            return;
        }
        const auto alive = pointer_.alive_token();
        const auto here = still_here();
        UndecidedPress press;
        undecided_[code] = &press;
        const bool taken = offer_key(event, false);
        if (!*alive) return;
        const bool still_down = undecided_[code] == &press;
        if (still_down) undecided_[code] = nullptr;
        if (!here()) return;
        if (still_down) taken_keys_[code] = taken;
        if (taken) {
            if (press.release) offer_taken_key(*press.release, false);
            else key_was_used(event);
            return;
        }
        forward_key(event);
        if (press.release) forward_key(*press.release);
    }

    void key_up(XKeyEvent& event, std::size_t code) {
        held_keys_[code] = false;
        if (auto* const press = std::exchange(undecided_[code], nullptr)) {
            press->release = event;
        } else if (taken_keys_[code]) {
            taken_keys_[code] = false;
            offer_taken_key(event, false);
        } else {
            forward_key(event);
        }
    }

    // Offers one key to the editor and returns whether it took it. The answer
    // means nothing when a callback ended this attachment.
    bool offer_key(XKeyEvent& event, bool repeat) {
        const auto here = still_here();
        const bool down = event.type == KeyPress;
        const KeyCode key = key_code_from(event);
        const uint16_t modifiers = modifiers_from(event.state);
        PluginKeyOffer offer{{key, modifiers, down, repeat},
                             /*is_function_key=*/static_cast<int>(key) >= 256};
        // In a DAW only a Control chord may be the editor's own shortcut.
        offer.offer_global_hook = owns_keyboard_ || is_main_modifier(modifiers);
        const auto answer = route_plugin_key(root_, offer);
        if (!here()) return false;
        // Alt with a letter opens a menu; AltGr is another modifier.
        return answer == PluginKeyDisposition::consumed ||
               (answer == PluginKeyDisposition::insert_as_text && down &&
                (modifiers & kModAlt) == 0 && type_text(event));
    }

    // A repeat or the release of a press the editor took.
    void offer_taken_key(XKeyEvent& event, bool repeat) {
        const auto here = still_here();
        offer_key(event, repeat);
        if (here()) key_was_used(event);
    }

    void key_was_used(const XKeyEvent& event) {
        needs_repaint_ = true;
        sync_keyboard(event.time, May::when_active);
    }

    void forward_key(const XKeyEvent& event) {
        // A key the host itself sent here must not bounce back to it.
        if (event.send_event) return;
        Window target = keyboard_borrowed_ && !owns_keyboard_ ? previous_focus_ : None;
        if (target == None || target == PointerRoot) {
            target = parent_of_window();
            if (target == None) return;
        }
        XEvent forwarded{};
        forwarded.xkey = event;
        forwarded.xkey.window = target;
        XSendEvent(display_, target, True,
                   event.type == KeyPress ? KeyPressMask : KeyReleaseMask, &forwarded);
    }

    bool has_design_viewport() const {
        return design_width_ > 0.0f && design_height_ > 0.0f;
    }

    bool wants_ticks() const {
        return animating_ || frame_clock_.has_active_subscribers() ||
               frame_clock_.has_activity_subscribers();
    }

    // Only an application's editor answers screen readers. It connects on a
    // tick, not when attached, because the content may be added in between and
    // the exported tree is the one of that moment.
    void serve_screen_reader() {
        if (!owns_keyboard_) return;
        screen_reader_.serve(root_, still_here(),
                             [this](void* provider) { report_place(provider); });
    }

    // The window gets no event when the one around it moves, so this asks.
    void report_place(void* provider) {
        const IgnoreXErrors ignore(display_);
        int x = 0, y = 0;
        Window child = None;
        if (!XTranslateCoordinates(display_, window_, DefaultRootWindow(display_), 0, 0, &x, &y,
                                   &child))
            return;
        float scale = 1, scale_y = 1, offset_x = 0, offset_y = 0;
        if (!design_viewport_transform(scale, scale_y, offset_x, offset_y)) {
            scale = 1;
            offset_x = offset_y = 0;
        }
        accessibility_set_window_geometry(provider, x, y, scale * dimensions_.scale(),
                                          offset_x * dimensions_.scale(), offset_y * dimensions_.scale());
    }

    // A frame that did not reach the screen is painted again when it is due,
    // even when nothing asks for one.
    void retry_failed_frame() {
#if SK_MILESTONE >= 160
        if (!attached_) retry_.cancel();
        else if (!hidden_ && retry_.take_due(render::FrameRetry::Clock::now())) paint();
#endif
    }

    bool paint() {
        const IgnoreXErrors ignore(display_);
        needs_repaint_ = false;
        caches_unwanted_ = hidden_;  // a first frame can come while it is hidden
#if SK_MILESTONE >= 160
        if (retry_.pending()) return false;
#endif
        const auto alive = pointer_.alive_token();
        if (gpu_lost()) replace_lost_gpu();
        if (!*alive) return false;
#if SK_MILESTONE >= 160
        // Seed from this attempt, never from a previous Skia frame.
        attempt_outcome_ = render::FrameOutcome::failed;
        const bool reached_output = paint_once();
        if (is_attached()) retry_.finish(attempt_outcome_, render::FrameRetry::Clock::now());
        return reached_output;
    }

    bool paint_once() {
#endif
        if (!gpu_ready_ || !gpu_->begin_frame()) return false;
        auto* canvas = skia_->begin_frame();
        if (!canvas) {
#if SK_MILESTONE >= 160
            // Settle through the surface so the unwrapped drawable is
            // discarded and recovered, not presented as ready.
            attempt_outcome_ =
                skia_->present_frame(*gpu_, skia_->last_frame_outcome());
#else
            gpu_->end_frame();
#endif
            return false;
        }
        canvas->set_fill_color(canvas::Color::hex(background_rgb_));
        canvas->fill_rect(0, 0, dimensions_.exact_width(), dimensions_.exact_height());
        if (root_presentation_allowed()) {
            float sx, sy, tx, ty;
            if (design_viewport_transform(sx, sy, tx, ty)) {
                root_.set_bounds({0, 0, design_width_, design_height_});
                root_.layout_children_if_needed();
                const int saved = canvas->save_count();
                canvas->save();
                canvas->translate(tx, ty);
                canvas->scale(sx, sy);
                root_.paint_all(*canvas);
                View::paint_overlays(*canvas, &root_);
                canvas->restore_to_count(saved);
            } else {
                root_.paint_all(*canvas);
                View::paint_overlays(*canvas, &root_);
            }
        }
        auto outcome = skia_->present_frame(*gpu_, skia_->end_frame());
        // Dawn takes work for a lost GPU without an error, and shows nothing.
        if (gpu_lost()) outcome = render::FrameOutcome::failed;
        else if (render::frame_reached_output(outcome)) gpu_loss_.frame_shown();
#if SK_MILESTONE >= 160
        attempt_outcome_ = outcome;
#endif
#if SK_MILESTONE >= 160
        if (render::frame_reached_output(outcome))
#endif
            clear_pending_dirty();
        return render::frame_reached_output(outcome);
    }

    void start_gpu() {
        // A replacement can fail transiently while the driver is rebuilding.
        // Keep the resize and reattach recovery path enabled until a surface
        // is actually ready.
        gpu_given_up_ = true;
        if (test_faults::gpu_start_fails(gpu_start_attempts_++)) {
            release_gpu(GpuSurfaceState::unavailable);
            return;
        }
        if (create_surface()) {
            gpu_ready_ = true;
            gpu_given_up_ = false;
            publish_gpu_surface(gpu_.get(), GpuSurfaceState::ready);
        } else {
            release_gpu(GpuSurfaceState::unavailable);
        }
    }

    bool create_surface() {
        std::string error;
        if (!render::ensure_editor_dawn_procs(&error))
            return no_gpu_painting("Dawn is not available: " + error);
        gpu_ = render::GpuSurface::create_dawn();
        if (!gpu_) return no_gpu_painting("this build has no Dawn device");
        render::GpuSurface::Config config;
        config.width = dimensions_.native_width();
        config.height = dimensions_.native_height();
        config.vsync = vsync_;
        render::GpuSurface::X11NativeHandle native{display_, window_};
        config.native_surface_handle = &native;
        if (!gpu_->initialize(config))
            return no_gpu_painting("the X11 surface did not initialize");
        render::SkiaSurface::Config skia_config;
        skia_config.width = dimensions_.width();
        skia_config.height = dimensions_.height();
        skia_config.scale_factor = dimensions_.scale();
        skia_ = render::SkiaSurface::create(*gpu_, skia_config);
        if (!skia_ || !skia_->is_available())
            return no_gpu_painting("Skia could not draw on the surface");
        auto device = render::GpuDevice::from_surface(*gpu_);
        if (!device) return no_gpu_painting(device.error().message);
        gpu_device_ = std::move(device).value();
        return true;
    }

    bool no_gpu_painting(const std::string& reason) {
        runtime::log_error("Plug-in editor: no GPU painting, {}", reason);
        return false;
    }

    // Observers hear that the surface is gone while it still exists, and one of
    // them may close the editor. Returns whether it is still open.
    bool release_gpu(GpuSurfaceState next) {
        const auto alive = pointer_.alive_token();
        gpu_ready_ = false;
        gpu_release_in_progress_ = true;
        publish_gpu_surface(nullptr, next);
        if (!*alive) return false;
        gpu_device_ = {};
        skia_.reset();
        gpu_.reset();
        gpu_release_in_progress_ = false;
        if (std::exchange(gpu_recovery_requested_, false) && !gpu_recovery_dispatching_ &&
            gpu_given_up_) {
            gpu_recovery_dispatching_ = true;
            const bool still_open = try_given_up_gpu_again();
            if (!still_open) return false;
            gpu_recovery_dispatching_ = false;
            // A failed deferred retry remains eligible for a later resize or
            // attach, but must not recursively retry from this notification.
            gpu_recovery_requested_ = false;
        }
        return true;
    }

    // A driver that was reset or updated, or a GPU that was taken away.
    bool gpu_lost() const { return gpu_ready_ && gpu_device_.is_lost(); }

    // The window can have one swapchain, so the old one goes first. Once the GPU
    // is given up the editor stays blank: nothing else can paint here yet.
    void replace_lost_gpu() {
        if (!gpu_loss_.may_restart()) {
            runtime::log_error("Linux plug-in editor: the GPU was lost again and again, so the "
                               "editor stays blank until it is resized or attached again");
            gpu_given_up_ = true;
            release_gpu(GpuSurfaceState::unavailable);
            return;
        }
        runtime::log_warn("Linux plug-in editor: the GPU was lost; starting it again");
        if (release_gpu(GpuSurfaceState::pending)) start_gpu();
    }

    // Returns whether the editor is still open.
    bool try_given_up_gpu_again() {
        if (gpu_release_in_progress_) {
            if (gpu_given_up_) gpu_recovery_requested_ = true;
            return true;
        }
        if (!gpu_given_up_) return true;
        const auto alive = pointer_.alive_token();
        gpu_given_up_ = false;
        gpu_loss_.reset();
#if SK_MILESTONE >= 160
        retry_.cancel();  // the next frame need not wait for the last one's retry
#endif
        start_gpu();
        return *alive;
    }

    void apply_native_size() {
        if (!display_ || !window_) return;
        resize_echo_.note_self_resize(XNextRequest(display_));
        XResizeWindow(display_, window_, dimensions_.native_width(), dimensions_.native_height());
        XFlush(display_);
    }

    bool apply_scale(float scale) {
        const IgnoreXErrors ignore(display_);
        if (scale == dimensions_.scale()) return true;
        // Clamp before multiplying by the new scale, including a caller moving
        // between the smallest and largest representable scales.
        dimensions_.set_logical_size(x11_logical_size(dimensions_.width(), scale),
                                     x11_logical_size(dimensions_.height(), scale));
        dimensions_.set_scale(scale);
        apply_native_size();
        const auto here = still_here();
        if (!try_given_up_gpu_again() || !here()) return false;
        resize_surfaces();
        repaint();
        // A still pointer is now over a different logical position.
        if (attached_ && hover_cursor_.has_pointer()) {
            hover_cursor_.set_pointer(root_point(hover_x_, hover_y_));
            deliver_hover_move(root_, root_point(hover_x_, hover_y_));
            if (!here()) return false;
        }
        return true;
    }

    void resize_surfaces() {
        if (gpu_release_in_progress_ || !gpu_) return;
        gpu_->resize(dimensions_.native_width(),
                     dimensions_.native_height());
        if (skia_) skia_->resize(dimensions_.width(), dimensions_.height(), dimensions_.scale());
    }

#if SK_MILESTONE >= 160
    render::FrameRetry retry_;
    render::FrameOutcome attempt_outcome_ = render::FrameOutcome::failed;
#endif
    View& root_;
    Display* display_ = nullptr;
    X11ResizeEcho resize_echo_;
    Window window_ = 0;
    HostPointerSession pointer_{root_};
    HoverCursorTracker hover_cursor_;
    int hover_x_ = 0, hover_y_ = 0;  // the pointer in the window
    X11Cursor cursor_;
    X11ScreenReader screen_reader_;
    ClickCounter clicks_;
    const bool owns_keyboard_;
    bool keyboard_borrowed_ = false;
    bool keys_selected_ = false;
    X11TextInput text_input_;
    // Compared only, never used: either view may be gone.
    View* ticked_focus_ = nullptr;
    View* typing_into_ = nullptr;
    std::bitset<256> held_keys_;
    std::bitset<256> taken_keys_;      // held keys whose press the editor took
    std::bitset<256> composing_keys_;  // held keys whose press the input method took
    std::array<UndecidedPress*, 256> undecided_{};  // held keys whose press is with a callback
    Window attached_parent_ = None;    // an application's window, whose focus the editor follows
    Window pressed_with_focus_ = None;  // where the last click left the keyboard
    bool unmapped_ = false;            // since its last Expose, by itself or with its parent
    bool lost_by_hiding_ = false;      // the keyboard, and showing the editor takes it back
    Window previous_focus_ = None;
    int previous_revert_ = RevertToNone;
    unsigned long returned_focus_serial_ = 0;
    HostWindowScale dimensions_;
    X11DisplayScale desktop_scale_;
    bool scale_from_caller_ = false;
    uint32_t background_rgb_ = kEditorHostClearRgb;
    bool vsync_ = true;
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    std::function<void()> idle_callback_;
    bool needs_repaint_ = true;
    bool animating_ = false;
    bool ticked_ = false;  // advance_frame() runs since the attach
    bool attached_ = false;
    std::uint64_t attachment_ = 0;  // counts attaches and detaches
    bool hidden_ = false;      // it, or a window around it, is unmapped
    double next_look_ = 0.0;
    bool caches_unwanted_ = false;  // hidden, and a frame still uses some
    bool gpu_ready_ = false;
    bool gpu_release_in_progress_ = false;
    bool gpu_recovery_requested_ = false;
    bool gpu_recovery_dispatching_ = false;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    bool design_top_align_ = false;
    std::function<void(uint32_t, uint32_t)> resize_callback_;
    std::unique_ptr<render::GpuSurface> gpu_;
    std::unique_ptr<render::SkiaSurface> skia_;
    render::GpuDevice gpu_device_;  // gpu_'s, to ask whether it was lost
    bool gpu_given_up_ = false;
    unsigned long gpu_start_attempts_ = 0;
    render::GpuLossRecovery gpu_loss_;
};

}  // namespace

std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(
    View& root, const PluginViewHost::Options& options) {
    return std::make_unique<X11PluginViewHost>(root, options);
}

}  // namespace vellum::view::detail
