#include <vellum/runtime/log.hpp>
#include <vellum/view/click_counter.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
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
#include <vellum/render/headless_surface.hpp>
#include <vellum/render/skia_surface.hpp>
#include "include/core/SkMilestone.h"

#include <X11/XKBlib.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/keysym.h>

#include "x11_resize_echo.hpp"

#include <algorithm>
#include <atomic>
#include <bitset>
#include <cstdint>
#include <memory>
#include <string>
#include <utility>
#include <vector>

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

// The keys an open dropdown takes; every other key goes back to the host.
KeyCode navigation_key_from(KeySym key) {
    switch (key) {
        case XK_Up: return KeyCode::up;
        case XK_Down: return KeyCode::down;
        case XK_Left: return KeyCode::left;
        case XK_Right: return KeyCode::right;
        case XK_Home: return KeyCode::home;
        case XK_End: return KeyCode::end_;
        case XK_Return: case XK_KP_Enter: return KeyCode::enter;
        case XK_Escape: return KeyCode::escape;
        default: return KeyCode::unknown;
    }
}

class X11PluginViewHost final : public PluginViewHost {
public:
    X11PluginViewHost(View& root, const Options& options)
        : root_(root), size_(options.size), background_rgb_(options.background_rgb),
          vsync_(options.present_policy == PresentPolicy::vsync) {
        if (root_.frame_clock() == nullptr) root_.set_frame_clock(&frame_clock_);
        mark_gpu_surface_pending();
        display_ = XOpenDisplay(nullptr);
        if (!display_) {
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }

        window_ = XCreateSimpleWindow(display_, DefaultRootWindow(display_), 0, 0,
                                      size_.width, size_.height, 0, 0, background_rgb_);
        if (!window_) {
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
        if (root_.frame_clock() == &frame_clock_) root_.set_frame_clock(nullptr);
#if SK_MILESTONE >= 160
        retry_.cancel();
#endif
        const IgnoreXErrors ignore(display_);
        if (display_ && window_) {
            return_keyboard();
            XUnmapWindow(display_, window_);
            XDestroyWindow(display_, window_);
            XSync(display_, False);
        }
        invalidate_gpu_surface();
        gpu_device_ = {};
        skia_.reset();
        gpu_.reset();
        if (display_) XCloseDisplay(display_);
    }

    NativeViewHandle native_handle() override {
        return reinterpret_cast<void*>(static_cast<uintptr_t>(window_));
    }

    // Fails, with is_attached() false, when the parent is gone or the DAW has
    // destroyed this window: its surface went with it, so the editor needs a
    // new host.
    void attach_to_parent(NativeViewHandle parent) override {
        attached_ = false;
        const Window parent_window = static_cast<Window>(reinterpret_cast<uintptr_t>(parent));
        const IgnoreXErrors ignore(display_);
        if (display_ && window_ && parent_window)
            XReparentWindow(display_, window_, parent_window, 0, 0);
        if (parent_of_window() != parent_window || !parent_window) {
            runtime::log_error("Linux plug-in editor: not attached, because {}",
                               parent_window ? "the DAW's window or the editor's own is gone"
                                             : "the DAW gave no window");
            if (display_ && window_) XUnmapWindow(display_, window_);
            return;
        }
        XMapWindow(display_, window_);
        XFlush(display_);
        attached_ = true;
        hidden_ = false;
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
        if (!abandon_input()) return;
        return_keyboard();
        XUnmapWindow(display_, window_);
        XReparentWindow(display_, window_, DefaultRootWindow(display_), 0, 0);
        XFlush(display_);
        attached_ = false;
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
        size_ = {width, height};
        if (display_ && window_) {
            resize_echo_.note_self_resize(XNextRequest(display_));
            XResizeWindow(display_, window_, width, height);
        }
        if (!try_given_up_gpu_again()) return;
        resize_surfaces();
        repaint();
    }

    Size get_size() const override { return size_; }

    void set_design_viewport(float width, float height) override {
        design_width_ = width;
        design_height_ = height;
        root_.set_bounds(has_design_viewport()
            ? Rect{0, 0, design_width_, design_height_}
            : Rect{0, 0, static_cast<float>(size_.width), static_cast<float>(size_.height)});
        root_.layout_children_if_needed();
        repaint();
    }

    void set_design_viewport_top_align(bool top_align) override {
        design_top_align_ = top_align;
        repaint();
    }

    Point window_to_root_point(Point point) const override {
        return WindowHost::design_viewport_window_to_root(
            point, size_.width, size_.height, design_width_, design_height_, design_top_align_);
    }

    bool design_viewport_transform(float& sx, float& sy, float& tx, float& ty) const override {
        return WindowHost::compute_design_viewport_transform(
            size_.width, size_.height, design_width_, design_height_, sx, sy, tx, ty,
            design_top_align_);
    }

    bool is_gpu_backed() const override { return gpu_ready_; }
    render::GpuSurface* gpu_surface() const override { return gpu_.get(); }
    bool present_first_frame() override { return paint(); }

    // Paints a frame, and so shows it as well.
    std::vector<uint8_t> capture_back_buffer_png() override {
        const auto alive = pointer_.alive_token();
        render::HeadlessSurface::Rgba frame;
        readback_ = &frame;
        paint();
        if (!*alive) return {};
        readback_ = nullptr;
        if (frame.empty()) return {};
        return render::HeadlessSurface::encode_png(frame);
    }

    GpuCacheUsage gpu_cache_usage() const override {
        if (!skia_) return {};
        const auto bytes = skia_->gpu_cache_bytes();
        return {bytes.budgeted, bytes.purgeable};
    }

    void release_gpu_caches() override {
        if (skia_) skia_->trim_gpu_resources(render::SkiaSurface::TrimLevel::everything());
    }

    void set_scale_factor(float scale) override {
        if (scale <= 0.0f) return;
        const IgnoreXErrors ignore(display_);
        scale_factor_ = scale;
        resize_surfaces();
        repaint();
    }

    float scale_factor() const override { return scale_factor_; }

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
    // Handles every queued X event without painting. Widget, script and resize
    // callbacks may destroy this host, and then this returns false. The pointer
    // session goes with the host, so its token says so.
    bool drain_x_events() {
        const IgnoreXErrors ignore(display_);
        const auto alive = pointer_.alive_token();
        while (XPending(display_)) {
            XEvent event{};
            XNextEvent(display_, &event);
            if (event.type == Expose) {
                hidden_ = false;
                needs_repaint_ = true;  // one frame per pump, after all its input
            } else if (event.type == ConfigureNotify) {
                // An echo of an earlier set_size() must not undo a later one.
                if (resize_echo_.is_stale(event.xconfigure.serial)) continue;
                const auto width = static_cast<uint32_t>(std::max(0, event.xconfigure.width));
                const auto height = static_cast<uint32_t>(std::max(0, event.xconfigure.height));
                if (width != size_.width || height != size_.height) {
                    size_ = {width, height};
                    if (!try_given_up_gpu_again()) return false;
                    resize_surfaces();
                    // A copy, because the callback may destroy the host.
                    const auto resized = resize_callback_;
                    if (resized) resized(width, height);
                }
            } else if (event.type == UnmapNotify) {
                next_look_ = 0.0;  // hidden, or only moved to another parent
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
        // A timer or script may have closed the overlay that needed the keyboard.
        if (keyboard_borrowed_) sync_keyboard(CurrentTime);
        if (hover_changed) needs_repaint_ = true;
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
        return window_to_root_point({static_cast<float>(x), static_cast<float>(y)});
    }

    // Any delivery below may destroy this host, so what follows one checks.
    void handle_input(XEvent& event) {
        const auto alive = pointer_.alive_token();
        switch (event.type) {
            case ButtonPress:
                button_down(event.xbutton);
                if (*alive) sync_keyboard(event.xbutton.time);
                break;
            case ButtonRelease:
                pointer_.release(root_point(event.xbutton.x, event.xbutton.y),
                                 button_from(event.xbutton.button),
                                 modifiers_from(event.xbutton.state));
                // A drag that ends outside the window gets no leave event.
                if (*alive && !pointer_.any_held() && !inside(event.xbutton.x, event.xbutton.y))
                    pointer_left();
                if (*alive) sync_keyboard(event.xbutton.time);
                break;
            case MotionNotify:
                pointer_.motion(root_point(event.xmotion.x, event.xmotion.y),
                                modifiers_from(event.xmotion.state),
                                held_buttons_from(event.xmotion.state));
                break;
            case EnterNotify:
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
                if (event.xfocus.detail != NotifyPointer && has_keyboard()) select_events(true);
                break;
            case FocusOut:
                // A grab is not a loss, and neither is giving the keyboard back.
                // NotifyPointer is the focus moving between the DAW's windows
                // while the pointer is over this one.
                if (event.xfocus.mode != NotifyNormal || event.xfocus.detail == NotifyPointer ||
                    event.xfocus.serial == returned_focus_serial_ || has_keyboard())
                    break;
                keyboard_gone();
                abandon_input();
                break;
            default:
                break;
        }
    }

    bool inside(int x, int y) const {
        return x >= 0 && y >= 0 && x < static_cast<int>(size_.width) &&
               y < static_cast<int>(size_.height);
    }

    void pointer_left() { deliver_hover_move(root_, {-1.0f, -1.0f}, kModNone); }

    // The DAW destroyed its window, and this one with it, before the editor.
    void window_destroyed() {
        window_ = None;
        attached_ = false;
        frame_pump_.suspend();
        ticked_ = false;
        keyboard_borrowed_ = false;
        taken_keys_.reset();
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
        XSelectInput(display_, window_,
                     ExposureMask | StructureNotifyMask | ButtonPressMask | ButtonReleaseMask |
                         PointerMotionMask | EnterWindowMask | LeaveWindowMask | FocusChangeMask |
                         (keys ? KeyPressMask | KeyReleaseMask : NoEventMask));
    }

    // Closes an open dropdown and ends any press, when no release may arrive.
    // Returns false when a callback destroyed this host.
    bool abandon_input() {
        const auto alive = pointer_.alive_token();
        ComboBox::close_active_popup(root_);
        if (*alive) pointer_.cancel(kModNone, /*buttons_lost=*/true);
        return *alive;
    }

    void button_down(const XButtonEvent& event) {
        const Point point = root_point(event.x, event.y);
        const uint16_t modifiers = modifiers_from(event.state);
        // Buttons 4 to 7 are one wheel line up, down, left and right.
        if (event.button >= 4 && event.button <= 7) {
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

    // The keyboard belongs to the plug-in's host. The editor borrows it only
    // while a dropdown or an overlay needs it, and hands on every key they
    // decline.
    void sync_keyboard(Time time) {
        if (!root_overlay_owns_keyboard(root_)) {
            // The key that closed it is still down: the DAW never saw its
            // press, so its release ends here too.
            if (taken_keys_.none() || taken_keys_are_up()) return_keyboard();
            return;
        }
        if (keyboard_borrowed_) return;
        XGetInputFocus(display_, &previous_focus_, &previous_revert_);
        if (previous_focus_ == window_) return;
        select_events(true);
        XSetInputFocus(display_, window_, RevertToParent, time);
        keyboard_borrowed_ = true;
    }

    // A window manager's grab can take the release of a key pressed here.
    bool taken_keys_are_up() {
        char down[32] = {};
        XQueryKeymap(display_, down);
        // A release this pump has not read yet still has to end here.
        if (XEventsQueued(display_, QueuedAlready) > 0) return false;
        for (std::size_t code = 0; code < taken_keys_.size(); ++code)
            if (taken_keys_[code] && (down[code / 8] >> (code % 8) & 1)) return false;
        return true;
    }

    void return_keyboard() {
        const bool borrowed = keyboard_borrowed_;
        if (!borrowed) return;
        const bool ours = has_keyboard();
        keyboard_gone();
        if (!ours) return;
        returned_focus_serial_ = NextRequest(display_);
        XSetInputFocus(display_, previous_focus_, previous_revert_, CurrentTime);
    }

    void keyboard_gone() {
        keyboard_borrowed_ = false;
        taken_keys_.reset();
        select_events(false);
    }

    bool has_keyboard() const {
        if (!window_) return false;
        Window focused = None;
        int revert = 0;
        XGetInputFocus(display_, &focused, &revert);
        return focused == window_;
    }

    // None when there is no window, or the DAW has destroyed it.
    Window parent_of_window() const {
        if (!display_ || !window_) return None;
        Window root = None, parent = None, *children = nullptr;
        unsigned count = 0;
        if (XQueryTree(display_, window_, &root, &parent, &children, &count) == 0) return None;
        if (children) XFree(children);
        return parent;
    }

    void key_event(XKeyEvent& event) {
        const auto alive = pointer_.alive_token();
        const bool down = event.type == KeyPress;
        const std::size_t code = event.keycode % taken_keys_.size();
        // Repeats and the release go where the press went.
        const bool press_taken = taken_keys_[code];
        bool taken = false;
        if (root_overlay_owns_keyboard(root_)) {
            const KeyEvent key{navigation_key_from(XLookupKeysym(&event, 0)),
                               modifiers_from(event.state), down, false};
            taken = route_plugin_key(root_, {key, /*is_function_key=*/true}) !=
                    PluginKeyDisposition::forward_to_host;
            if (!*alive) return;
        }
        taken_keys_[code] = down && (taken || press_taken);
        if (press_taken || (down && taken)) {
            sync_keyboard(event.time);
            return;
        }
        // A key the host itself sent here must not bounce back to it.
        if (!event.send_event) forward_key(event);
    }

    void forward_key(const XKeyEvent& event) {
        Window target = keyboard_borrowed_ ? previous_focus_ : None;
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
        canvas->fill_rect(0, 0, size_.width, size_.height);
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
                canvas->restore_to_count(saved);
            } else {
                root_.paint_all(*canvas);
            }
        }
        const auto submitted = skia_->end_frame();
        if (readback_ && (!render::frame_reached_output(submitted) ||
                          !skia_->read_current_rgba(readback_->pixels, readback_->width,
                                                    readback_->height)))
            *readback_ = {};
        auto outcome = skia_->present_frame(*gpu_, submitted);
        // Dawn takes work for a lost GPU without an error, and shows nothing.
        if (gpu_lost()) outcome = render::FrameOutcome::failed;
        else gpu_loss_.frame_shown();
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
        if (create_surface()) {
            gpu_ready_ = true;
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
        config.width = static_cast<uint32_t>(size_.width * scale_factor_);
        config.height = static_cast<uint32_t>(size_.height * scale_factor_);
        config.vsync = vsync_;
        render::GpuSurface::X11NativeHandle native{display_, window_};
        config.native_surface_handle = &native;
        if (!gpu_->initialize(config))
            return no_gpu_painting("the X11 surface did not initialize");
        render::SkiaSurface::Config skia_config;
        skia_config.width = size_.width;
        skia_config.height = size_.height;
        skia_config.scale_factor = scale_factor_;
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
        publish_gpu_surface(nullptr, next);
        if (!*alive) return false;
        gpu_device_ = {};
        skia_.reset();
        gpu_.reset();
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

    void resize_surfaces() {
        if (!gpu_) return;
        gpu_->resize(static_cast<uint32_t>(size_.width * scale_factor_),
                     static_cast<uint32_t>(size_.height * scale_factor_));
        if (skia_) skia_->resize(size_.width, size_.height, scale_factor_);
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
    ClickCounter clicks_;
    bool keyboard_borrowed_ = false;
    std::bitset<256> taken_keys_;  // held keys whose press an overlay took
    Window previous_focus_ = None;
    int previous_revert_ = RevertToNone;
    unsigned long returned_focus_serial_ = 0;
    Size size_{};
    uint32_t background_rgb_ = kEditorHostClearRgb;
    bool vsync_ = true;
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    std::function<void()> idle_callback_;
    bool needs_repaint_ = true;
    bool animating_ = false;
    bool ticked_ = false;  // advance_frame() runs since the attach
    bool attached_ = false;
    bool hidden_ = false;      // it, or a window around it, is unmapped
    double next_look_ = 0.0;
    bool caches_unwanted_ = false;  // hidden, and a frame still uses some
    bool gpu_ready_ = false;
    float scale_factor_ = 1.0f;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    bool design_top_align_ = false;
    std::function<void(uint32_t, uint32_t)> resize_callback_;
    std::unique_ptr<render::GpuSurface> gpu_;
    std::unique_ptr<render::SkiaSurface> skia_;
    render::HeadlessSurface::Rgba* readback_ = nullptr;  // set during a capture
    render::GpuDevice gpu_device_;  // gpu_'s, to ask whether it was lost
    bool gpu_given_up_ = false;
    render::GpuLossRecovery gpu_loss_;
};

}  // namespace

std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(
    View& root, const PluginViewHost::Options& options) {
    return std::make_unique<X11PluginViewHost>(root, options);
}

}  // namespace vellum::view::detail
