#include <vellum/runtime/log.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/click_counter.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/hover_cursor.hpp>
#include <vellum/view/overlay_dismissal.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view_lifecycle.hpp>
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

#include "x11_cursor.hpp"
#include "x11_drop_target.hpp"
#include "x11_resize_echo.hpp"
#include "x11_screen_reader.hpp"
#include "x11_text_input.hpp"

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

class X11PluginViewHost final : public PluginViewHost {
public:
    X11PluginViewHost(View& root, const Options& options)
        : root_(root), owns_keyboard_(options.keyboard == Options::Keyboard::owned),
          size_(options.size), background_rgb_(options.background_rgb),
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
        drop_target_.open(display_, window_);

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
            drop_target_.close();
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
        if (owns_keyboard_) XSelectInput(display_, parent_window, FocusChangeMask);
        XFlush(display_);
        attached_ = true;
        hidden_ = false;
        if (owns_keyboard_ && daw_is_active()) take_keyboard(CurrentTime);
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
        screen_reader_.close();
        if (!release_key_focus() || !abandon_input()) return;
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
        drop_target_.cancel(root_);  // last, because a view may destroy this host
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
        const EditorCallScope call;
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
        const EditorCallScope call;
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
                // An application window gets the keyboard back from the window
                // manager, and its editor takes it from there.
                if (event.type == FocusIn && owns_keyboard_ && attached_ &&
                    event.xfocus.detail != NotifyInferior && event.xfocus.detail != NotifyPointer)
                    take_keyboard(CurrentTime);
                continue;
            }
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
            } else if (event.type == ClientMessage || event.type == SelectionNotify) {
                const bool views_ran = drop_target_.handle(
                    event, root_, [this](Point point) { return window_to_root_point(point); },
                    [&]() -> bool { return *alive; });
                if (*alive && views_ran) needs_repaint_ = true;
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
                hover_cursor_.set_pointer(root_point(event.xmotion.x, event.xmotion.y));
                pointer_.motion(root_point(event.xmotion.x, event.xmotion.y),
                                modifiers_from(event.xmotion.state),
                                held_buttons_from(event.xmotion.state));
                break;
            case EnterNotify:
                hover_cursor_.set_pointer(root_point(event.xcrossing.x, event.xcrossing.y));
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
                // The DAW took the keyboard: a field that kept the focus would
                // take it straight back. An application's field keeps it.
                if (owns_keyboard_ || release_key_focus()) abandon_input();
                break;
            default:
                break;
        }
    }

    bool inside(int x, int y) const {
        return x >= 0 && y >= 0 && x < static_cast<int>(size_.width) &&
               y < static_cast<int>(size_.height);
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
        attached_ = false;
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
        if (release_gpu(GpuSurfaceState::unavailable) && abandon_input())
            drop_target_.cancel(root_);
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

    // The view that takes keys on its own: a text field, or an open list.
    View* key_focus() const {
        View* focus = plugin_key_focus(root_);
        return focus && (focus->accepts_text_input() || focus->accepts_navigation_input())
                   ? focus : nullptr;
    }

    // The keyboard belongs to the plug-in's host. The editor borrows it only
    // while a text field, a dropdown or an overlay needs it, and hands on every
    // key they decline. An application's editor keeps it.
    void sync_keyboard(Time time) {
        if (!owns_keyboard_ && !key_focus() && !root_overlay_owns_keyboard(root_)) {
            // The key that closed it is still down: the DAW never saw its
            // press, so its release ends here too.
            if (taken_keys_.none() || taken_keys_are_up()) return_keyboard();
        } else {
            take_keyboard(time);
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
        if (keyboard_borrowed_ || (new_focus && daw_is_active())) sync_keyboard(CurrentTime);
        else sync_text_input();
    }

    void take_keyboard(Time time) {
        if (keyboard_borrowed_ || !window_) return;
        XGetInputFocus(display_, &previous_focus_, &previous_revert_);
        if (previous_focus_ == window_) return;
        select_events(true);
        XSetInputFocus(display_, window_, RevertToParent, time);
        keyboard_borrowed_ = has_keyboard();
        if (!keyboard_borrowed_) select_events(false);  // the DAW's window is not shown yet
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

    // Ends typing. Returns false when the view's callback destroyed this host.
    bool release_key_focus() {
        View* const focus = key_focus();
        if (!focus) return true;
        const auto alive = pointer_.alive_token();
        focus->release_input_focus();
        focus->on_focus_changed(false);
        return *alive;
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
        Window focused = None;
        int revert = 0;
        XGetInputFocus(display_, &focused, &revert);
        const Window mine = top_level(window_);
        return mine != None && top_level(focused) == mine;
    }

    // A window manager's grab can take the release of a key pressed here.
    bool taken_keys_are_up() {
        char down[32] = {};
        XQueryKeymap(display_, down);
        // A release this tick has not read yet still has to end here.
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
        if (owns_keyboard_) XSetInputFocus(display_, parent_of_window(), RevertToParent, CurrentTime);
        else XSetInputFocus(display_, previous_focus_, previous_revert_, CurrentTime);
    }

    void keyboard_gone() {
        keyboard_borrowed_ = false;
        forget_keys();
        select_events(false);
        sync_text_input();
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

    static std::size_t key_index(const XKeyEvent& event) { return event.keycode % 256; }

    void forget_keys() {
        taken_keys_.reset();
        composing_keys_.reset();
        held_keys_.reset();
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
        const auto alive = pointer_.alive_token();
        const std::size_t code = key_index(event);
        const bool composed = composing_keys_[code];
        composing_keys_[code] = false;
        if (!down && composed) return;
        // Repeats and the release go where the press went.
        const bool press_taken = taken_keys_[code];
        const bool repeat = down && held_keys_[code];
        held_keys_[code] = down;
        bool taken = false;
        if (press_taken || (down && !repeat)) {
            const KeyCode key = key_code_from(event);
            const uint16_t modifiers = modifiers_from(event.state);
            PluginKeyOffer offer{{key, modifiers, down, repeat},
                                 /*is_function_key=*/static_cast<int>(key) >= 256};
            // In a DAW only a Control chord may be the editor's own shortcut.
            offer.offer_global_hook = owns_keyboard_ || is_main_modifier(modifiers);
            const auto answer = route_plugin_key(root_, offer);
            if (!*alive) return;
            // Alt with a letter opens a menu; AltGr is another modifier.
            taken = answer == PluginKeyDisposition::consumed ||
                    (answer == PluginKeyDisposition::insert_as_text && down &&
                     (modifiers & kModAlt) == 0 && type_text(event));
            if (!*alive) return;
        }
        taken_keys_[code] = down && (taken || press_taken);
        if (press_taken || (down && taken)) {
            needs_repaint_ = true;
            sync_keyboard(event.time);
            return;
        }
        // A key the host itself sent here must not bounce back to it.
        if (!event.send_event) forward_key(event);
    }

    void forward_key(const XKeyEvent& event) {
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
        const auto alive = pointer_.alive_token();
        screen_reader_.serve(root_, [&] { return *alive && attached_; },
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
        accessibility_set_window_geometry(provider, x, y, scale, offset_x, offset_y);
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
    HoverCursorTracker hover_cursor_;
    X11Cursor cursor_;
    X11ScreenReader screen_reader_;
    X11DropTarget drop_target_;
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
