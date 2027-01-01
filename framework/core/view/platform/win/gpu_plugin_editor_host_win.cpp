#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view_lifecycle.hpp>

#include <vellum/platform/win/text_convert.hpp>
#include <vellum/render/gpu_proc_installer.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/render/headless_surface.hpp>
#include <vellum/render/skia_surface.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/view/accessibility_provider.hpp>
#include <vellum/view/click_counter.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/host_window_scale.hpp>
#include <vellum/view/hover_cursor.hpp>
#include <vellum/view/platform/win_plugin_input_router.hpp>
#include <vellum/view/platform/win_pointer_input.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include "include/core/SkMilestone.h"
#include <vellum/view/window_host.hpp>

#include "accessibility_win_internal.hpp"
#include "win_display_refresh.hpp"

#include <imm.h>

#include <bitset>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <exception>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

#if defined(_MSC_VER)
#pragma comment(lib, "imm32")
#endif

namespace vellum::view::detail {
namespace {

// win_pointer_input.hpp repeats these numbers so that it builds everywhere.
static_assert(win_input::kMkLButton == MK_LBUTTON && win_input::kMkRButton == MK_RBUTTON &&
              win_input::kMkMButton == MK_MBUTTON && win_input::kMkShift == MK_SHIFT &&
              win_input::kMkControl == MK_CONTROL);
static_assert(win_input::kWmLButtonDown == WM_LBUTTONDOWN &&
              win_input::kWmLButtonUp == WM_LBUTTONUP &&
              win_input::kWmRButtonDown == WM_RBUTTONDOWN &&
              win_input::kWmRButtonUp == WM_RBUTTONUP &&
              win_input::kWmMButtonDown == WM_MBUTTONDOWN &&
              win_input::kWmMButtonUp == WM_MBUTTONUP);

static_assert(win_input::kGcsCompStr == GCS_COMPSTR && win_input::kGcsCompAttr == GCS_COMPATTR &&
              win_input::kGcsCompClause == GCS_COMPCLAUSE &&
              win_input::kGcsCursorPos == GCS_CURSORPOS &&
              win_input::kGcsResultStr == GCS_RESULTSTR);

HCURSOR load_cursor(View::CursorStyle style) {
    const uint16_t cursor = win_input::system_cursor(style);
    return cursor ? LoadCursorW(nullptr, MAKEINTRESOURCEW(cursor)) : nullptr;
}

class WinPluginViewHost;
LRESULT CALLBACK host_wnd_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam);

// The editor window's class. Its name carries this module's handle, so two
// plug-ins in one process never run each other's window procedure, and it goes
// with the last editor, so nothing of this module stays behind when the host
// application unloads it.
class HostWindowClass {
public:
    HostWindowClass() {
        std::lock_guard lock(mutex());
        if (users()++ > 0) {
            registered_ = true;
            return;
        }
        WNDCLASSW wc{};
        wc.lpfnWndProc = host_wnd_proc;
        wc.hInstance = module();
        wc.hCursor = load_cursor(View::CursorStyle::default_);
        wc.lpszClassName = name();
        wc.style = CS_OWNDC;
        registered_ = RegisterClassW(&wc) != 0 || replace_leftover(wc);
        if (!registered_) --users();
    }
    // An editor that closes while Windows destroys its window goes before that
    // window does. The class then stays, for replace_leftover().
    ~HostWindowClass() {
        if (!registered_) return;
        std::lock_guard lock(mutex());
        if (--users() == 0) UnregisterClassW(name(), module());
    }
    HostWindowClass(const HostWindowClass&) = delete;
    HostWindowClass& operator=(const HostWindowClass&) = delete;

    explicit operator bool() const { return registered_; }

    static HINSTANCE module() {
        static const HINSTANCE handle = [] {
            HMODULE found = nullptr;
            GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                                   GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                               reinterpret_cast<LPCWSTR>(&host_wnd_proc), &found);
            return found;
        }();
        return handle;
    }
    static const wchar_t* name() {
        static const std::wstring text =
            L"VellumPluginEditorHost_" +
            std::to_wstring(reinterpret_cast<std::uintptr_t>(module()));
        return text.c_str();
    }

private:
    static bool replace_leftover(const WNDCLASSW& wc) {
        if (GetLastError() != ERROR_CLASS_ALREADY_EXISTS) return false;
        UnregisterClassW(name(), module());
        if (RegisterClassW(&wc)) return true;
        // Its last window may still be on the way out. Only a class of this
        // module will do.
        WNDCLASSW found{};
        return GetClassInfoW(module(), name(), &found) && found.lpfnWndProc == host_wnd_proc;
    }
    static std::mutex& mutex() {
        static std::mutex lock;
        return lock;
    }
    static int& users() {
        static int count = 0;
        return count;
    }
    bool registered_ = false;
};

class WinPluginViewHost final : public PluginViewHost {
public:
    WinPluginViewHost(View& root, const Options& options)
        : root_(root), window_(options.size.width, options.size.height, 1.0f),
          background_rgb_(options.background_rgb),
          use_gpu_(options.use_gpu), present_policy_(options.present_policy),
          enable_gpu_timing_(options.enable_gpu_timing),
          shares_keyboard_(options.keyboard == Options::Keyboard::shared_with_host) {
        mark_gpu_surface_pending();
        if (!window_class_) {
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }
        hwnd_ = CreateWindowExW(0, HostWindowClass::name(), L"",
                                WS_POPUP | WS_CLIPCHILDREN,
                                0, 0, static_cast<int>(window_.native_width()),
                                static_cast<int>(window_.native_height()), nullptr, nullptr,
                                HostWindowClass::module(), this);
        if (hwnd_) {
            use_window_dpi();
            accessibility_ = AccessibilityRegistration(init_uia_accessibility(root_, hwnd_, [this] {
                const double dpi = scale_factor();
                float sx, sy, tx, ty;
                if (!design_viewport_transform(sx, sy, tx, ty))
                    return UiaClientTransform{dpi, dpi};
                return UiaClientTransform{sx * dpi, sy * dpi, tx * dpi, ty * dpi};
            }));
        } else {
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
        }
    }

    ~WinPluginViewHost() override {
        destroying_ = true;
        cancel_retry();
        if (hwnd_)
            SetWindowLongPtrW(hwnd_, GWLP_USERDATA, 0);
        // A control still held would otherwise never hear that its press ended.
        guard_input([this] { lose_pointer(); });
        end_composition();
        if (is_attached() && GetFocus() == hwnd_) return_keyboard();
        guard_input([this] { stop_frames(); });
        invalidate_gpu_surface();
        skia_.reset();
        gpu_.reset();
        if (hwnd_)
            DestroyWindow(hwnd_);
        hwnd_ = nullptr;
    }

    NativeViewHandle native_handle() override { return hwnd_; }

    void attach_to_parent(NativeViewHandle parent) override {
        if (!hwnd_) return;
        HWND parent_hwnd = static_cast<HWND>(parent);
        if (!parent_hwnd) {
            detach();
            return;
        }
        SetWindowLongPtrW(hwnd_, GWL_STYLE,
                          (GetWindowLongPtrW(hwnd_, GWL_STYLE) & ~WS_POPUP) |
                              WS_CHILD | WS_VISIBLE);
        SetParent(hwnd_, parent_hwnd);
        // The parent may be on a monitor with another DPI.
        use_window_dpi();
        apply_native_size(SWP_SHOWWINDOW);
        ensure_surface();
        // Views hear that the clock is there, and may close or detach the editor.
        const auto alive = pointer_.alive_token();
        start_frames();
        if (*alive && is_attached()) repaint();
    }

    bool is_attached() const noexcept override {
        return hwnd_ && GetParent(hwnd_) != nullptr;
    }

    void detach() override {
        cancel_retry();
        if (!hwnd_) return;
        const auto alive = pointer_.alive_token();
        guard_input([this] { stop_frames(); });
        if (*alive) guard_input([this] { lose_pointer(); });
        if (*alive) guard_input([this] { release_keyboard(); });
        if (!*alive || !hwnd_) return;
        // Without its parent this is a top-level window: hide it first, or it
        // would stay on the desktop.
        ShowWindow(hwnd_, SW_HIDE);
        SetParent(hwnd_, nullptr);
        SetWindowLongPtrW(hwnd_, GWL_STYLE,
                          (GetWindowLongPtrW(hwnd_, GWL_STYLE) & ~(WS_CHILD | WS_VISIBLE)) |
                              WS_POPUP);
    }

    // While frames run, the next one paints. A paint message would come before
    // the frame timer's, so an editor that asks again on every paint would
    // never see another frame.
    void repaint() override {
        needs_repaint_ = true;
        if (hwnd_ && !frames_running_) InvalidateRect(hwnd_, nullptr, FALSE);
    }

    void set_idle_callback(std::function<void()> callback) override {
        idle_callback_ = std::move(callback);
    }

    void set_size(uint32_t width, uint32_t height) override {
        window_.set_logical_size(width, height);
        apply_native_size(SWP_NOMOVE);
        resize_surfaces();
        repaint();
    }

    Size get_size() const override { return {window_.width(), window_.height()}; }

    void set_resize_callback(std::function<void(uint32_t, uint32_t)> callback) override {
        resize_callback_ = std::move(callback);
    }

    float scale_factor() const override { return window_.scale(); }

    // The caller's scale replaces the window's DPI from here on.
    void set_scale_factor(float scale) override {
        if (!(scale > 0.0f)) return;
        scale_from_caller_ = true;
        apply_scale(scale);
    }

    void set_design_viewport(float width, float height) override {
        design_width_ = width;
        design_height_ = height;
        root_.set_bounds(has_design_viewport()
            ? Rect{0, 0, design_width_, design_height_}
            : Rect{0, 0, static_cast<float>(window_.width()),
                   static_cast<float>(window_.height())});
        root_.layout_children_if_needed();
        repaint();
    }

    void set_design_viewport_top_align(bool top_align) override {
        design_top_align_ = top_align;
        repaint();
    }

    Point window_to_root_point(Point point) const override {
        return WindowHost::design_viewport_window_to_root(
            point, window_.width(), window_.height(), design_width_, design_height_,
            design_top_align_);
    }

    bool design_viewport_transform(float& sx, float& sy, float& tx, float& ty) const override {
        return WindowHost::compute_design_viewport_transform(
            window_.width(), window_.height(), design_width_, design_height_, sx, sy, tx, ty,
            design_top_align_);
    }

    bool is_gpu_backed() const override { return gpu_ready_; }
    render::GpuSurface* gpu_surface() const override { return gpu_.get(); }
    bool present_first_frame() override { return paint(); }

    std::vector<uint8_t> capture_back_buffer_png() override {
        if (!gpu_ready_ || !gpu_->begin_frame()) return {};
        auto* canvas = skia_->begin_frame();
        // No drawable to wrap: settle the frame through the surface, so the
        // acquired drawable is not presented as ready and a retry is queued.
        const auto submitted = canvas ? (paint_scene(*canvas), skia_->end_frame())
                                      : skia_->last_frame_outcome();
        std::vector<uint8_t> pixels;
        uint32_t width = 0, height = 0;
        const bool ok = skia_->read_current_rgba(pixels, width, height);
        // Present through the surface, so a failed native present is
        // reported and recovered like any other frame.
        const auto presented = skia_->present_frame(*gpu_, submitted);
        if (render::settle_frame(presented).request_repaint) repaint();
        if (!ok) return {};
        return render::HeadlessSurface::encode_png({std::move(pixels), width, height});
    }

    bool paint() {
#if SK_MILESTONE >= 160
        if (retry_.pending()) return false;
        // Seed from this attempt, never from a previous Skia frame.
        attempt_outcome_ = render::FrameOutcome::failed;
        const bool reached_output = paint_once();
        if (is_attached()) retry_.finish(attempt_outcome_, render::FrameRetry::Clock::now());
        if (retry_.pending() && !SetTimer(hwnd_, retry_timer_id, 300, nullptr))
            retry_.cancel();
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
        paint_scene(*canvas);
        const auto outcome = skia_->present_frame(*gpu_, skia_->end_frame());
#if SK_MILESTONE >= 160
        attempt_outcome_ = outcome;
#endif
        if (render::settle_frame(outcome).retire_damage) clear_pending_dirty();
        return render::frame_reached_output(outcome);
    }

    static constexpr UINT_PTR retry_timer_id = 1;
    static constexpr UINT_PTR frame_timer_id = 2;
    // Just under the 15.6 ms that Windows counts in unless a program asks for
    // finer timers; 16 would wait for the second count.
    static constexpr UINT frame_interval_ms = 15;
    // While nothing of the editor is visible, the timer only looks whether that
    // changed: Windows does not tell a child that its parent was hidden.
    static constexpr UINT hidden_interval_ms = 250;
    // One frame behind every other message, for a thread that cannot keep up.
    static constexpr UINT yield_interval_ms = 10;
    static constexpr UINT refresh_message = WM_APP + 0x4A;

    void cancel_retry() {
#if SK_MILESTONE >= 160
        if (hwnd_) KillTimer(hwnd_, retry_timer_id);
        retry_.cancel();
#endif
    }

    void handle_retry_timer() {
#if SK_MILESTONE >= 160
        if (!is_attached()) { cancel_retry(); return; }
        // Windows may deliver a timer early or leave an old message queued.
        if (!retry_.take_due(render::FrameRetry::Clock::now())) return;
        KillTimer(hwnd_, retry_timer_id);
        paint();
#endif
    }

    void handle_paint_message() {
        // Shown again: do not wait for the slow timer.
        if (frames_running_ && frame_timer_ms_ == hidden_interval_ms)
            pace_frames(frame_interval_ms);
        needs_repaint_ = false;
        paint();
    }

    // One frame: scripts, hover, the clock and its animations, then a paint if
    // any of them changed what is shown. Every step may close the editor or
    // take it off its parent.
    void handle_frame_timer() {
        // A callback that runs its own message loop must not start another frame.
        if (in_frame_ || !frames_running_) return;
        if (!IsWindowVisible(hwnd_)) {
            frame_pump_.note_frame_skipped();
            pace_frames(hidden_interval_ms);
            return;
        }
        pace_frames(frame_interval_ms);
        const auto alive = pointer_.alive_token();
        in_frame_ = true;
        guard_input([this] { run_frame(); });
        if (*alive) in_frame_ = false;
    }

    // The display refreshed. A posted message comes before input and painting,
    // so busy editors on one thread could keep the application from ever
    // hearing its user. A frame that has to yield takes the timer once instead:
    // Windows delivers that after everything else.
    void handle_refresh(WPARAM id, bool failed) {
        if (!frames_running_ || !refresh_.is_current(id)) return;
        if (failed) {
            refresh_.stop();
            frame_timer_ms_ = 0;
            pace_frames(frame_interval_ms);
            return;
        }
        const bool others_wait = HIWORD(GetQueueStatus(QS_INPUT | QS_PAINT)) != 0;
        if (frame_yield_.yields(std::chrono::steady_clock::now(), refresh_.waited(), others_wait) &&
            pace_frames(yield_interval_ms))
            return;
        const auto alive = pointer_.alive_token();
        handle_frame_timer();
        // Only now may the next one be posted.
        if (*alive) refresh_.frame_done();
    }

    void run_frame() {
        const auto alive = pointer_.alive_token();
        const auto open = [&] { return *alive && frames_running_; };
        // A copy, since the callback may replace itself.
        if (const auto idle = idle_callback_) idle();
        if (!open()) return;
        // Content may have moved under a still pointer.
        const bool owed = settle_stationary_hover_for_frame(root_, needs_repaint_);
        if (!open()) return;
        needs_repaint_ = needs_repaint_ || owed;
        if (hover_cursor_.poll(root_)) apply_cursor();
        // A drag hears about Shift and the like even while another window has
        // the keyboard.
        if (const uint16_t modifiers = keyboard_modifiers();
            std::exchange(drag_modifiers_, modifiers) != modifiers && pointer_.any_held()) {
            if (deliver_modifier_keys_changed(root_, modifiers) && *alive) needs_repaint_ = true;
            if (!open()) return;
        }
        const double now = std::chrono::duration<double>(
            std::chrono::steady_clock::now().time_since_epoch()).count();
        const auto tick = begin_host_frame(&root_, frame_clock_, frame_pump_, now, needs_repaint_);
        if (!open()) return;
        if (tick.should_render) {
            advance_host_frame(&root_, frame_clock_, tick.dt);
            if (!open()) return;
        }
        if (host_frame_composites(tick, needs_repaint_)) {
            needs_repaint_ = false;
            paint();
            if (!open()) return;
        }
        // A script may have focused or left a text field. Only the active
        // window's editor takes the keyboard for one, and an overlay that was
        // open already does not pull it back from the parent.
        View* focus = focused_input_under_root(root_);
        const bool field_needs_keys =
            focus && (focus->accepts_text_input() || focus->accepts_navigation_input());
        if (GetFocus() == hwnd_ ||
            (field_needs_keys && GetActiveWindow() == GetAncestor(hwnd_, GA_ROOT)))
            sync_keyboard();
    }

    void handle_size_message() {
        // Windows sends WM_SIZE from inside the host's own SetWindowPos; that
        // size is already known, and nobody needs to be told about it.
        if (!hwnd_ || sizing_window_) return;
        RECT rect{};
        if (!GetClientRect(hwnd_, &rect)) return;
        const auto change = window_.note_native_size(static_cast<uint32_t>(rect.right),
                                                     static_cast<uint32_t>(rect.bottom));
        if (!change.native) return;
        resize_surfaces();
        repaint();
        if (!change.logical) return;
        // A copy, since the callback may replace itself or close the editor.
        if (const auto callback = resize_callback_) callback(window_.width(), window_.height());
    }

    void handle_dpi_message() { use_window_dpi(); }

    // ── Pointer ──────────────────────────────────────────────────────────
    //
    // Each call into the view tree may run code that closes this editor, so
    // none touches the host afterwards without asking alive_token() first.

    void handle_button_down(UINT message, WPARAM wparam, LPARAM lparam) {
        const MouseButton button = win_input::mouse_button_from_message(message);
        const int x = client_x(lparam), y = client_y(lparam);
        const Point point = root_point(x, y);
        const int clicks = clicks_.press(
            button, static_cast<uint32_t>(GetMessageTime()), x, y,
            {GetDoubleClickTime(), GetSystemMetrics(SM_CXDOUBLECLK) / 2,
             GetSystemMetrics(SM_CYDOUBLECLK) / 2});
        if (pointer_.button() == MouseButton::none) hover_cursor_.set_pointer(point);
        const auto alive = pointer_.alive_token();
        // The click may move the caret, and the input method would go on at the
        // old place.
        end_composition();
        if (!*alive || !is_attached()) return;
        const bool captured = pointer_.press(point, button, mouse_modifiers(wparam), clicks);
        if (!*alive) return;
        // A callback may have pumped the release already.
        if (captured && pointer_.button() != MouseButton::none) {
            owns_capture_ = true;
            SetCapture(hwnd_);
            // The window that had the capture hears of it before SetCapture
            // returns, and may close or detach this editor.
            if (!*alive) return;
            if (!owns_capture_ && GetCapture() == hwnd_) ReleaseCapture();
            if (!is_attached()) return;
        }
        show_input();
        sync_keyboard();
    }

    void handle_button_up(UINT message, WPARAM wparam, LPARAM lparam) {
        const auto alive = pointer_.alive_token();
        const int x = client_x(lparam), y = client_y(lparam);
        const bool ended = pointer_.release(root_point(x, y),
                                            win_input::mouse_button_from_message(message),
                                            mouse_modifiers(wparam));
        if (!*alive) return;
        if (ended) release_capture();
        RECT client{};
        // A drag that ends outside the window gets no leave message of its own.
        if (!owns_capture_ && GetClientRect(hwnd_, &client) && !PtInRect(&client, POINT{x, y}))
            pointer_left();
        else
            show_input();
        if (*alive) sync_keyboard();
    }

    void handle_mouse_move(WPARAM wparam, LPARAM lparam) {
        if (!tracking_leave_) {
            TRACKMOUSEEVENT track{sizeof(track), TME_LEAVE, hwnd_, 0};
            tracking_leave_ = TrackMouseEvent(&track) != FALSE;
        }
        const Point point = root_point(client_x(lparam), client_y(lparam));
        hover_cursor_.set_pointer(point);
        const auto alive = pointer_.alive_token();
        const bool ended = pointer_.motion(point, mouse_modifiers(wparam),
                                           win_input::held_buttons(static_cast<uint32_t>(wparam)));
        if (!*alive) return;
        if (ended) release_capture();
        show_input();
    }

    void handle_mouse_leave() {
        tracking_leave_ = false;
        if (owns_capture_) return;  // a drag goes on outside the window
        const auto alive = pointer_.alive_token();
        // Without the capture, a release outside the window never arrives.
        if (pointer_.any_held()) pointer_.cancel(keyboard_modifiers(), /*buttons_lost=*/true);
        if (*alive) pointer_left();
    }

    void handle_capture_changed(LPARAM lparam) {
        // Not a loss when the host released it, or took it a second time.
        if (!owns_capture_ || reinterpret_cast<HWND>(lparam) == hwnd_) return;
        const auto alive = pointer_.alive_token();
        lose_pointer();
        if (*alive) repaint();
    }

    void handle_wheel(WPARAM wparam, LPARAM lparam, bool horizontal) {
        // Wheel positions are in screen coordinates, unlike every other
        // pointer message.
        POINT position{client_x(lparam), client_y(lparam)};
        if (!ScreenToClient(hwnd_, &position)) return;
        const float lines = win_input::wheel_steps(static_cast<uint32_t>(wparam), horizontal);
        const auto alive = pointer_.alive_token();
        deliver_mouse_wheel(root_, root_point(position.x, position.y), horizontal ? lines : 0.0f,
                            horizontal ? 0.0f : lines,
                            WheelAttributes{mouse_modifiers(wparam), /*precise=*/false},
                            WheelHost{});
        if (*alive) show_input();
    }

    // ── Keyboard ─────────────────────────────────────────────────────────
    //
    // plugin_key_routing.hpp decides which keys the editor keeps. The others go
    // to the parent window as if it had the focus.

    void handle_key(UINT message, WPARAM wparam, LPARAM lparam) {
        const auto key = static_cast<uint32_t>(wparam) & 0xFF;
        const bool down = message == WM_KEYDOWN || message == WM_SYSKEYDOWN;
        const auto alive = pointer_.alive_token();
        const uint16_t modifiers =
            win_input::without_alt_gr(keyboard_modifiers(), key_down(VK_RMENU));
        // The input method had this key's press, so nobody else gets its release.
        const size_t physical = physical_key(lparam);
        const bool input_method_had_it = !down && input_method_keys_.test(physical);
        input_method_keys_.reset(physical);
        // Until this press is known to be text, its characters are nobody's.
        ignored_presses_.set(physical, down);
        if (win_input::is_modifier_key(key)) {
            const bool delivered = deliver_modifier_keys_changed(root_, modifiers);
            if (!*alive) return;
            if (delivered) repaint();
            if (!input_method_had_it) forward_key(message, wparam, lparam);
            return;
        }
        std::vector<MSG> typed;
        if (down && !take_characters(physical, typed)) return;
        const bool system = message == WM_SYSKEYDOWN || message == WM_SYSKEYUP;
        PluginKeyOffer offer;
        offer.key = {win_input::key_code_from_virtual_key(key), modifiers, down,
                     (lparam & (LPARAM{1} << 30)) != 0};
        // A key with no character, such as a function or media key, is never text.
        offer.is_function_key = MapVirtualKeyW(key, MAPVK_VK_TO_CHAR) == 0;
        const auto open = [alive]() -> bool { return *alive; };
        if (!down) {
            // A release goes where its press went, wherever the focus is now.
            if (kept_keys_.test(key)) {
                kept_keys_.reset(key);
                route_editor_key(root_, offer, open);
            } else if (!input_method_had_it) {
                forward_key(message, wparam, lparam);
            }
        } else if (system || !needs_keyboard() ||
                   (offer.key.is_repeat && !kept_keys_.test(key))) {
            forward_key(message, wparam, lparam);
        } else {
            const auto answer = route_editor_key(root_, offer, open, shares_keyboard_);
            if (!*alive) return;
            kept_keys_.set(key, answer != PluginKeyDisposition::forward_to_host);
            if (answer == PluginKeyDisposition::insert_as_text) {
                ignored_presses_.reset(physical);
                for (const MSG& character : typed) {
                    insert_character(character);
                    if (!*alive) return;
                }
            } else if (answer == PluginKeyDisposition::forward_to_host) {
                forward_key(message, wparam, lparam);
            }
        }
        if (!*alive) return;
        show_input();
        sync_keyboard();
    }

    // Takes the characters that TranslateMessage queued for this press. They
    // stand behind every key message already queued, so left there they could
    // arrive after another key. Text from elsewhere keeps its place: what came
    // before them is inserted first, what came after them stays in the queue.
    // Returns whether the editor is still open.
    bool take_characters(size_t physical, std::vector<MSG>& typed) {
        const auto alive = pointer_.alive_token();
        const auto next = [&](MSG& message, UINT remove) {
            return *alive && hwnd_ && PeekMessageW(&message, hwnd_, WM_CHAR, WM_CHAR, remove);
        };
        MSG message{};
        while (next(message, PM_NOREMOVE)) {
            if (!typed.empty() && physical_key(message.lParam) != physical) break;
            if (!next(message, PM_REMOVE)) break;
            if (physical_key(message.lParam) == physical)
                typed.push_back(message);
            else
                handle_character(message);
        }
        return *alive && hwnd_;
    }

    // A character that did not come with a press: text an input method has
    // committed, or that a program sends. One that names a press the editor
    // did not take as text is dropped.
    void handle_character(const MSG& message) {
        if (ignored_presses_.test(physical_key(message.lParam)))
            characters_.reset();
        else
            insert_character(message);
    }

    void insert_character(const MSG& message) {
        const std::u16string units =
            characters_.push(static_cast<char16_t>(message.wParam), message.lParam);
        if (units.empty() || !text_field_owns_keys(root_)) return;
        const auto alive = pointer_.alive_token();
        deliver_text_input(*focused_input_under_root(root_),
                           {platform::win_text::utf16_to_utf8(units.data(), units.size())});
        if (!*alive) return;
        show_input();
        sync_keyboard();
    }

    // This key stands for text that comes as characters: an input method is
    // composing, or a program is typing Unicode text. An input method hides
    // which key was pressed, but the release names it.
    void handle_text_key(UINT message, WPARAM wparam, LPARAM lparam) {
        ignored_presses_.reset(physical_key(lparam));
        ignored_presses_.reset(0);  // committed text often names no key
        if (wparam == VK_PROCESSKEY)
            input_method_keys_.set(physical_key(lparam),
                                   message == WM_KEYDOWN || message == WM_SYSKEYDOWN);
    }

    // ── Input method ─────────────────────────────────────────────────────
    //
    // A focused TextEditor shows the composition itself. For any other view
    // Windows shows it in a window of its own and sends the result as
    // characters.

    bool handle_composition_start() {
        if (!composition_.start(root_)) return false;
        place_candidate_window();
        return true;
    }

    bool is_composing() const { return composition_.active(); }

    void handle_composition(LPARAM flags) {
        const auto strings = win_input::composition_strings(static_cast<uint32_t>(flags));
        win_input::CompositionUpdate update;
        if (strings.cancelled) update.composing = std::string();
        if (HIMC context = ImmGetContext(hwnd_)) {
            if (strings.committed) update.committed = composition_string(context, GCS_RESULTSTR);
            if (strings.composing) update.composing = composition_string(context, GCS_COMPSTR);
            const LONG cursor = ImmGetCompositionStringW(context, GCS_CURSORPOS, nullptr, 0);
            update.cursor = cursor > 0 ? static_cast<int>(cursor) : 0;
            ImmReleaseContext(hwnd_, context);
        }
        const auto alive = pointer_.alive_token();
        if (!composition_.update(root_, update, [alive]() -> bool { return *alive; })) return;
        show_input();
        place_candidate_window();
        sync_keyboard();
    }

    void handle_composition_end() {
        const auto alive = pointer_.alive_token();
        if (composition_.end(root_, [alive]() -> bool { return *alive; })) show_input();
    }

    static std::string composition_string(HIMC context, DWORD which) {
        const LONG bytes = ImmGetCompositionStringW(context, which, nullptr, 0);
        if (bytes <= 0) return {};
        std::wstring units(static_cast<size_t>(bytes) / sizeof(wchar_t), L'\0');
        ImmGetCompositionStringW(context, which, units.data(), static_cast<DWORD>(bytes));
        return platform::win_text::from_wide(units.c_str());
    }

    // The input method's list of candidates goes below the caret and must not
    // cover it. Some input methods read the position, others the rectangle.
    void place_candidate_window() {
        TextEditor* field = win_input::composition_field(root_);
        HIMC context = hwnd_ && field ? ImmGetContext(hwnd_) : nullptr;
        if (!context) return;
        // The caret lies in the painted field as it does in the field itself.
        const Rect local = field->caret_rect();
        const Rect size = field->local_bounds();
        const Rect painted = field->painted_bounds_in_root();
        const float sx = size.width > 0.0f ? painted.width / size.width : 1.0f;
        const float sy = size.height > 0.0f ? painted.height / size.height : 1.0f;
        const Rect caret{painted.x + local.x * sx, painted.y + local.y * sy, local.width * sx,
                         local.height * sy};
        const POINT top = client_point({caret.x, caret.y});
        const POINT bottom = client_point({caret.x + caret.width, caret.y + caret.height});
        CANDIDATEFORM form{0, CFS_CANDIDATEPOS, {top.x, bottom.y}, {}};
        ImmSetCandidateWindow(context, &form);
        form.dwStyle = CFS_EXCLUDE;
        form.rcArea = {top.x, top.y, bottom.x, bottom.y};
        ImmSetCandidateWindow(context, &form);
        ImmReleaseContext(hwnd_, context);
    }

    bool shows_composition() const { return win_input::composition_field(root_) != nullptr; }

    // The text stays in its field, so the input method must not commit it again.
    void end_composition() {
        if (!composition_.active()) return;
        composition_.keep_text(root_);
        if (HIMC context = hwnd_ ? ImmGetContext(hwnd_) : nullptr) {
            ImmNotifyIME(context, NI_COMPOSITIONSTR, CPS_CANCEL, 0);
            ImmReleaseContext(hwnd_, context);
        }
    }

    // The keyboard went to another window: a text field left open would
    // otherwise take it straight back.
    void handle_focus_lost() {
        end_composition();
        kept_keys_.reset();
        input_method_keys_.reset();
        characters_.reset();
        if (std::exchange(returning_keyboard_, false)) return;
        previous_focus_ = nullptr;
        const auto alive = pointer_.alive_token();
        if (end_editor_key_input(root_) && *alive) repaint();
    }

    bool needs_keyboard() const { return !shares_keyboard_ || editor_needs_keyboard(root_); }

    // Windows asks for the cursor again on every move.
    void apply_cursor() const {
        SetCursor(load_cursor(hover_cursor_.published()));
    }

    // An exception must not leave a window procedure. The press it broke ends.
    template <typename Handler>
    void guard_input(Handler&& handler) {
        const auto alive = pointer_.alive_token();
        try {
            handler();
            return;
        } catch (const std::exception& error) {
            runtime::log_warn("editor input handler failed: {}", error.what());
        } catch (...) {
            runtime::log_warn("editor input handler failed: unknown exception");
        }
        if (!*alive) return;
        try {
            lose_pointer();
        } catch (...) {
            runtime::log_warn("editor pointer cancel failed");
        }
    }

    LRESULT handle_get_object(HWND hwnd, WPARAM wparam, LPARAM lparam) {
        return vellum_uia_handle_wm_getobject(accessibility_.get(), hwnd, wparam, lparam);
    }

    void handle_window_destroyed() {
        cancel_retry();
        owns_capture_ = false;
        hwnd_ = nullptr;
        accessibility_.release();
        composition_.keep_text(root_);
        // Last, since views hear that their press is over and the clock is gone,
        // and may close the editor.
        const auto alive = pointer_.alive_token();
        guard_input([this] { lose_pointer(); });
        if (*alive) guard_input([this] { stop_frames(); });
    }

    bool is_destroying() const { return destroying_; }

private:
    bool has_design_viewport() const {
        return design_width_ > 0.0f && design_height_ > 0.0f;
    }

    void start_frames() {
        if (frames_running_ || !is_attached()) return;
        frame_timer_ms_ = 0;
        refresh_.start(hwnd_, refresh_message);
        frames_running_ = pace_frames(frame_interval_ms);
        frame_pump_.suspend();
        if (!root_.frame_clock()) root_.set_frame_clock(&frame_clock_);
    }

    bool pace_frames(UINT interval) {
        if (frame_timer_ms_ == interval) return true;
        if (interval == frame_interval_ms && refresh_.resume()) {
            KillTimer(hwnd_, frame_timer_id);
        } else {
            // The same id replaces the running timer. Without one the display
            // goes on pacing the frames.
            if (!SetTimer(hwnd_, frame_timer_id, interval, nullptr)) return false;
            refresh_.pause();
        }
        frame_timer_ms_ = interval;
        return true;
    }

    void stop_frames() {
        refresh_.stop();
        if (std::exchange(frames_running_, false) && hwnd_) KillTimer(hwnd_, frame_timer_id);
        if (root_.frame_clock() == &frame_clock_) root_.set_frame_clock(nullptr);
    }

    // Follows the window's DPI unless the caller set a scale.
    void use_window_dpi() {
        const UINT dpi = hwnd_ && !scale_from_caller_ ? GetDpiForWindow(hwnd_) : 0;
        if (dpi) apply_scale(static_cast<float>(dpi) / 96.0f);
    }

    void apply_scale(float scale) {
        if (!window_.set_scale(scale)) return;
        apply_native_size(SWP_NOMOVE);
        resize_surfaces();
        repaint();
    }

    void apply_native_size(UINT flags) {
        if (!hwnd_) return;
        const bool nested = std::exchange(sizing_window_, true);
        SetWindowPos(hwnd_, nullptr, 0, 0, static_cast<int>(window_.native_width()),
                     static_cast<int>(window_.native_height()),
                     SWP_NOACTIVATE | SWP_NOZORDER | flags);
        sizing_window_ = nested;
    }

    static int client_x(LPARAM lparam) {
        return win_input::lparam_x(static_cast<uint32_t>(lparam));
    }
    static int client_y(LPARAM lparam) {
        return win_input::lparam_y(static_cast<uint32_t>(lparam));
    }
    Point root_point(int x, int y) const {
        return window_to_root_point(window_.to_logical(x, y));
    }

    // A point of the root view, in the window's own pixels.
    POINT client_point(Point point) const {
        float sx, sy, tx, ty;
        if (design_viewport_transform(sx, sy, tx, ty)) point = {point.x * sx + tx, point.y * sy + ty};
        const float scale = window_.scale();
        return {static_cast<LONG>(std::lround(point.x * scale)),
                static_cast<LONG>(std::lround(point.y * scale))};
    }

    // The scan code and the extended-key bit.
    static size_t physical_key(LPARAM lparam) { return (lparam >> 16) & 0x1FF; }
    static bool key_down(int key) { return (GetKeyState(key) & 0x8000) != 0; }
    static uint16_t mouse_modifiers(WPARAM wparam) {
        return win_input::mouse_modifiers(static_cast<uint32_t>(wparam), key_down(VK_MENU),
                                          key_down(VK_LWIN) || key_down(VK_RWIN));
    }
    static uint16_t keyboard_modifiers() {
        return win_input::key_modifiers(key_down(VK_SHIFT), key_down(VK_CONTROL),
                                        key_down(VK_MENU),
                                        key_down(VK_LWIN) || key_down(VK_RWIN));
    }

    void release_capture() {
        // Cleared first: ReleaseCapture reports the change before it returns.
        if (std::exchange(owns_capture_, false) && GetCapture() == hwnd_) ReleaseCapture();
    }

    // The press is over and no release will come. Touches nothing afterwards.
    void lose_pointer() {
        release_capture();
        if (pointer_.any_held()) pointer_.cancel(keyboard_modifiers(), /*buttons_lost=*/true);
    }

    void pointer_left() {
        hover_cursor_.clear_pointer();
        const auto alive = pointer_.alive_token();
        root_.simulate_hover({-1, -1});
        if (*alive) repaint();
    }

    void forward_key(UINT message, WPARAM wparam, LPARAM lparam) {
        // Posted, so the parent's message loop translates it and applies its
        // accelerators as it would for a key of its own.
        if (!shares_keyboard_)
            DefWindowProcW(hwnd_, message, wparam, lparam);
        else if (HWND parent = GetParent(hwnd_))
            PostMessageW(parent, message, wparam, lparam);
    }

    // Takes the keyboard when the editor needs it and gives it back when it
    // does not. Moving the focus runs other windows' code, which may close the
    // editor, so this comes last.
    void sync_keyboard() {
        if (!is_attached()) return;
        // Another field was clicked, or a script moved the focus.
        if (composition_.lost_field(root_)) end_composition();
        const bool holds = GetFocus() == hwnd_;
        if (needs_keyboard()) {
            if (holds) return;
            previous_focus_ = GetFocus();
            SetFocus(hwnd_);
        } else if (holds) {
            return_keyboard();
        }
    }

    void return_keyboard() {
        HWND target = std::exchange(previous_focus_, nullptr);
        // The window that had it may be gone, or its handle may be another's.
        if (!target || !IsWindow(target) ||
            GetAncestor(target, GA_ROOT) != GetAncestor(hwnd_, GA_ROOT))
            target = GetParent(hwnd_);
        returning_keyboard_ = true;
        const auto alive = pointer_.alive_token();
        SetFocus(target);
        if (*alive) returning_keyboard_ = false;
    }

    void release_keyboard() {
        if (GetFocus() != hwnd_) return;
        const auto alive = pointer_.alive_token();
        end_editor_key_input(root_);
        if (*alive && is_attached()) return_keyboard();
    }

    void show_input() {
        if (hover_cursor_.poll(root_)) apply_cursor();
        repaint();
    }

    void ensure_surface() {
        if (gpu_ready_ || gpu_ || !use_gpu_ || !hwnd_ || !is_attached()) return;
        std::string proc_error;
        if (!render::ensure_editor_dawn_procs(&proc_error)) {
            report_gpu_failure("Dawn is not available: " + proc_error);
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }
        gpu_ = render::GpuSurface::create_dawn();
        if (!gpu_) {
            report_gpu_failure("this build has no Dawn device");
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }
        render::GpuSurface::Config config;
        config.width = window_.native_width();
        config.height = window_.native_height();
        config.vsync = present_policy_ == PresentPolicy::vsync;
        config.enable_gpu_timing = enable_gpu_timing_;
        config.backend_preference =
            render::GpuSurface::AdapterBackendPreference::d3d12;
        config.native_surface_handle = hwnd_;
        if (!gpu_->initialize(config)) {
            report_gpu_failure("the D3D12 surface did not initialize");
            invalidate_gpu_surface();
            gpu_.reset();
            return;
        }
        render::SkiaSurface::Config skia_config;
        skia_config.width = window_.width();
        skia_config.height = window_.height();
        skia_config.scale_factor = window_.scale();
        skia_ = render::SkiaSurface::create(*gpu_, skia_config);
        if (!skia_ || !skia_->is_available()) {
            report_gpu_failure("Skia could not draw on the surface");
            invalidate_gpu_surface();
            skia_.reset();
            gpu_.reset();
            return;
        }
        gpu_ready_ = true;
        publish_gpu_surface(gpu_.get(), GpuSurfaceState::ready);
    }

    // A failed editor tries again on later messages; say each reason once.
    void report_gpu_failure(const std::string& reason) {
        if (reason == gpu_failure_) return;
        gpu_failure_ = reason;
        runtime::log_error("Plug-in editor: no GPU painting, {}", reason);
    }

    void resize_surfaces() {
        if (!gpu_) return;
        gpu_->resize(window_.native_width(), window_.native_height());
        if (skia_)
            skia_->resize(window_.width(), window_.height(), window_.scale());
    }

    void paint_scene(canvas::Canvas& canvas) {
        canvas.set_fill_color(canvas::Color::hex(background_rgb_));
        canvas.fill_rect(0, 0, window_.exact_width(), window_.exact_height());
        if (!root_presentation_allowed()) return;
        float sx, sy, tx, ty;
        if (!design_viewport_transform(sx, sy, tx, ty)) {
            root_.paint_all(canvas);
            View::paint_overlays(canvas, &root_);
            return;
        }
        root_.set_bounds({0, 0, design_width_, design_height_});
        root_.layout_children_if_needed();
        const int saved = canvas.save_count();
        canvas.save();
        canvas.translate(tx, ty);
        canvas.scale(sx, sy);
        root_.paint_all(canvas);
        View::paint_overlays(canvas, &root_);
        canvas.restore_to_count(saved);
    }

#if SK_MILESTONE >= 160
    render::FrameRetry retry_;
    render::FrameOutcome attempt_outcome_ = render::FrameOutcome::failed;
#endif
    HostWindowClass window_class_;
    View& root_;
    HWND hwnd_ = nullptr;
    AccessibilityRegistration accessibility_;
    HostWindowScale window_;
    bool scale_from_caller_ = false;
    bool sizing_window_ = false;
    std::function<void(uint32_t, uint32_t)> resize_callback_;
    HostPointerSession pointer_{root_};
    HoverCursorTracker hover_cursor_;
    ClickCounter clicks_;
    bool owns_capture_ = false;
    bool tracking_leave_ = false;
    HWND previous_focus_ = nullptr;
    bool returning_keyboard_ = false;
    // Virtual keys whose press the editor kept and whose release is due.
    std::bitset<256> kept_keys_;
    // Physical keys whose press an input method took and whose release is due.
    std::bitset<512> input_method_keys_;
    // Physical keys whose last press was not text.
    std::bitset<512> ignored_presses_;
    win_input::CharacterInput characters_;
    win_input::Composition composition_;
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    DisplayRefresh refresh_;
    win_input::FrameYield frame_yield_;
    std::function<void()> idle_callback_;
    bool frames_running_ = false;
    UINT frame_timer_ms_ = 0;
    bool in_frame_ = false;
    bool needs_repaint_ = false;
    uint16_t drag_modifiers_ = 0;
    uint32_t background_rgb_ = kEditorHostClearRgb;
    bool use_gpu_ = false;
    bool gpu_ready_ = false;
    std::string gpu_failure_;
    bool destroying_ = false;
    PresentPolicy present_policy_ = PresentPolicy::nonblocking;
    bool enable_gpu_timing_ = false;
    bool shares_keyboard_ = true;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    bool design_top_align_ = false;
    std::unique_ptr<render::GpuSurface> gpu_;
    std::unique_ptr<render::SkiaSurface> skia_;
};

LRESULT CALLBACK host_wnd_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* host = reinterpret_cast<WinPluginViewHost*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (message == WM_NCCREATE) {
        const auto* create = reinterpret_cast<const CREATESTRUCTW*>(lparam);
        host = static_cast<WinPluginViewHost*>(create->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(host));
    }
    if (host && message == WM_NCDESTROY) {
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
        host->handle_window_destroyed();
    }
    if (host && message != WM_NCDESTROY && !host->is_destroying()) {
        const EditorCallScope call;
        switch (message) {
        case WM_GETOBJECT:
            if (const auto result = host->handle_get_object(hwnd, wparam, lparam))
                return result;
            break;
        case WM_PAINT: {
            PAINTSTRUCT paint{};
            BeginPaint(hwnd, &paint);
            host->handle_paint_message();
            EndPaint(hwnd, &paint);
            return 0;
        }
        case WM_TIMER:
            if (wparam == WinPluginViewHost::retry_timer_id) {
                host->handle_retry_timer();
                return 0;
            }
            if (wparam == WinPluginViewHost::frame_timer_id) {
                host->handle_frame_timer();
                return 0;
            }
            break;
        case WinPluginViewHost::refresh_message:
            host->handle_refresh(wparam, lparam != 0);
            return 0;
        case WM_ERASEBKGND:
            return 1;
        case WM_SIZE:
            host->guard_input([&] { host->handle_size_message(); });
            return 0;
        case WM_LBUTTONDOWN:
        case WM_RBUTTONDOWN:
        case WM_MBUTTONDOWN:
            host->guard_input([&] { host->handle_button_down(message, wparam, lparam); });
            return 0;
        case WM_LBUTTONUP:
        case WM_RBUTTONUP:
        case WM_MBUTTONUP:
            host->guard_input([&] { host->handle_button_up(message, wparam, lparam); });
            return 0;
        case WM_MOUSEMOVE:
            host->guard_input([&] { host->handle_mouse_move(wparam, lparam); });
            return 0;
        case WM_MOUSELEAVE:
            host->guard_input([&] { host->handle_mouse_leave(); });
            return 0;
        case WM_CAPTURECHANGED:
            host->guard_input([&] { host->handle_capture_changed(lparam); });
            return 0;
        case WM_MOUSEWHEEL:
        case WM_MOUSEHWHEEL:
            host->guard_input(
                [&] { host->handle_wheel(wparam, lparam, message == WM_MOUSEHWHEEL); });
            return 0;
        case WM_KEYDOWN:
        case WM_KEYUP:
        case WM_SYSKEYDOWN:
        case WM_SYSKEYUP:
            if (wparam == VK_PROCESSKEY || wparam == VK_PACKET) {
                host->handle_text_key(message, wparam, lparam);
                break;
            }
            host->guard_input([&] { host->handle_key(message, wparam, lparam); });
            return 0;
        case WM_CHAR:
            host->guard_input([&] { host->handle_character({hwnd, message, wparam, lparam}); });
            return 0;
        case WM_IME_SETCONTEXT:
            // A text field draws the composition, so Windows need not.
            if (wparam && host->shows_composition()) lparam &= ~LPARAM(ISC_SHOWUICOMPOSITIONWINDOW);
            break;
        case WM_IME_STARTCOMPOSITION:
        case WM_IME_COMPOSITION:
        case WM_IME_ENDCOMPOSITION: {
            // Asked first: text that a failing handler took must not come again.
            bool used = host->is_composing();
            host->guard_input([&] {
                if (message == WM_IME_STARTCOMPOSITION)
                    used = host->handle_composition_start();
                else if (used && message == WM_IME_COMPOSITION)
                    host->handle_composition(lparam);
                else if (used)
                    host->handle_composition_end();
            });
            if (used) return 0;
            break;
        }
        // The parent gets the key itself and makes its own.
        case WM_SYSCHAR:
        case WM_DEADCHAR:
        case WM_SYSDEADCHAR:
            return 0;
        // Keeps a parent that is a dialog from taking Tab, Enter and the arrows.
        case WM_GETDLGCODE:
            return host->needs_keyboard() ? DLGC_WANTALLKEYS : 0;
        case WM_KILLFOCUS:
            host->guard_input([&] { host->handle_focus_lost(); });
            return 0;
        case WM_SETCURSOR:
            if (LOWORD(lparam) != HTCLIENT || reinterpret_cast<HWND>(wparam) != hwnd) break;
            host->apply_cursor();
            return TRUE;
        case WM_DPICHANGED:
        case WM_DPICHANGED_AFTERPARENT:
            host->handle_dpi_message();
            return 0;
        default:
            break;
        }
    }
    return DefWindowProcW(hwnd, message, wparam, lparam);
}

}  // namespace

std::unique_ptr<PluginViewHost> make_platform_plugin_view_host(
    View& root, const PluginViewHost::Options& options) {
    return std::make_unique<WinPluginViewHost>(root, options);
}

}  // namespace vellum::view::detail
