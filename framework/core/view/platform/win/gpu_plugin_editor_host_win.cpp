#include <vellum/view/plugin_view_host.hpp>

#include <vellum/platform/win/text_convert.hpp>
#include <vellum/render/gpu_loss.hpp>
#include <vellum/render/gpu_pass.hpp>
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
#include <vellum/view/platform/win_pointer_input.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include "include/core/SkMilestone.h"
#include <vellum/view/window_host.hpp>

#include "../cpu_editor_frame.hpp"
#include "accessibility_win_internal.hpp"
#include "editor_drop_target.hpp"
#include "software_adapter_policy.hpp"
#include "wheel_setting.hpp"

#include <bitset>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <exception>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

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

HCURSOR load_cursor(View::CursorStyle style) {
    const uint16_t cursor = win_input::system_cursor(style);
    return cursor ? LoadCursorW(nullptr, MAKEINTRESOURCEW(cursor)) : nullptr;
}

class WinPluginViewHost;
LRESULT CALLBACK host_wnd_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam);
LRESULT CALLBACK cpu_window_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam);

bool environment_is(const char* name, const char* expected) {
    // Asked of Windows, not of this module's C runtime, which keeps a copy.
    char value[32];
    const DWORD length = GetEnvironmentVariableA(name, value, sizeof(value));
    return length > 0 && length < sizeof(value) && std::strcmp(value, expected) == 0;
}

ATOM register_host_class() {
    static std::once_flag once;
    static ATOM atom = 0;
    std::call_once(once, [] {
        WNDCLASSW wc{};
        wc.lpfnWndProc = host_wnd_proc;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.hCursor = load_cursor(View::CursorStyle::default_);
        wc.lpszClassName = L"VellumPluginEditorHostWin32";
        wc.style = CS_OWNDC;
        atom = RegisterClassW(&wc);
        if (!atom && GetLastError() == ERROR_CLASS_ALREADY_EXISTS)
            atom = 1;
    });
    return atom;
}

bool register_cpu_window_class() {
    static const bool registered = [] {
        WNDCLASSW wc{};
        wc.lpfnWndProc = cpu_window_proc;
        wc.hInstance = GetModuleHandleW(nullptr);
        wc.lpszClassName = L"VellumPluginEditorCpuFrameWin32";
        return RegisterClassW(&wc) || GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

class WinPluginViewHost final : public PluginViewHost {
public:
    WinPluginViewHost(View& root, const Options& options)
        : root_(root), window_(options.size.width, options.size.height, 1.0f),
          background_rgb_(options.background_rgb),
          use_gpu_(options.use_gpu), present_policy_(options.present_policy),
          enable_gpu_timing_(options.enable_gpu_timing),
          shares_keyboard_(options.keyboard == Options::Keyboard::shared_with_host) {
        // The GPU's surface is made on attach. An editor that wants none has
        // its answer now.
        if (use_gpu_) mark_gpu_surface_pending();
        else paint_on_cpu();
        if (!register_host_class()) {
            publish_gpu_surface(nullptr, GpuSurfaceState::unavailable);
            return;
        }
        hwnd_ = CreateWindowExW(0, L"VellumPluginEditorHostWin32", L"",
                                WS_POPUP | WS_CLIPCHILDREN,
                                0, 0, static_cast<int>(window_.native_width()),
                                static_cast<int>(window_.native_height()), nullptr, nullptr,
                                GetModuleHandleW(nullptr), this);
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
        drops_.close();
        // A control still held would otherwise never hear that its press ended.
        guard_input([this] { lose_pointer(); });
        if (is_attached() && GetFocus() == hwnd_) return_keyboard();
        guard_input([this] { stop_frames(); });
        release_gpu(GpuSurfaceState::unavailable);
        guard_input([this] { gpu_notice_.hide(root_); });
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
        if (GetParent(hwnd_) != parent_hwnd && !forget_presentation()) return;
        SetWindowLongPtrW(hwnd_, GWL_STYLE,
                          (GetWindowLongPtrW(hwnd_, GWL_STYLE) & ~WS_POPUP) |
                              WS_CHILD | WS_VISIBLE);
        SetParent(hwnd_, parent_hwnd);
        // The parent may be on a monitor with another DPI.
        use_window_dpi();
        apply_native_size(SWP_SHOWWINDOW);
        const auto alive = pointer_.alive_token();
        ensure_surface();
        if (!*alive || !is_attached()) return;
        drops_.open(root_, hwnd_, [this](int x, int y) { return root_point(x, y); },
                    [this] { repaint(); });
        start_frames();
        repaint();
    }

    bool is_attached() const noexcept override {
        return hwnd_ && GetParent(hwnd_) != nullptr;
    }

    void detach() override {
        cancel_retry();
        if (!hwnd_) return;
        drops_.close();
        const auto alive = pointer_.alive_token();
        guard_input([this] { stop_frames(); });
        if (*alive) guard_input([this] { lose_pointer(); });
        if (*alive) guard_input([this] { release_keyboard(); });
        if (!*alive || !hwnd_ || !forget_presentation()) return;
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

    GpuCacheUsage gpu_cache_usage() const override {
        if (!skia_) return {};
        const auto bytes = skia_->gpu_cache_bytes();
        return {bytes.budgeted, bytes.purgeable};
    }
    // Does not wait for a frame that the GPU still works on. The next frame
    // ticks free what that one used, unless the editor paints again first.
    void release_gpu_caches() override {
        if (painting_) return;
        caches_in_use_ = false;
        release_due_ = true;
        continue_release();
    }

    // One paint, which nothing may start inside another. A view may close,
    // detach or attach the editor while it paints, so the surfaces it draws in
    // are kept until the paint is over.
    struct PaintScope {
        explicit PaintScope(WinPluginViewHost& host)
            : host_(host), alive_(host.pointer_.alive_token()) {
            host_.painting_ = true;
            host_.caches_in_use_ = true;
            host_.release_due_ = false;
        }
        ~PaintScope() { if (open()) host_.painting_ = false; }
        PaintScope(const PaintScope&) = delete;
        PaintScope& operator=(const PaintScope&) = delete;

        // Called after layout, which may have changed them.
        void keep_surfaces() {
            on_cpu_ = host_.cpu_paint_;
            gpu_ = host_.gpu_;
            skia_ = host_.skia_;
        }
        render::GpuSurface& gpu() const { return *gpu_; }
        render::SkiaSurface& skia() const { return *skia_; }

        bool open() const { return *alive_; }
        // Whether the window still shows what is drawn here.
        bool current() const {
            return open() && host_.hwnd_ && host_.skia_ == skia_ && host_.cpu_paint_ == on_cpu_;
        }

    private:
        WinPluginViewHost& host_;
        decltype(std::declval<HostPointerSession&>().alive_token()) alive_;
        bool on_cpu_ = false;
        // The Skia surface goes first.
        std::shared_ptr<render::GpuSurface> gpu_;
        std::shared_ptr<render::SkiaSurface> skia_;
    };

    std::vector<uint8_t> capture_back_buffer_png() override {
        if (painting_) return {};
        PaintScope scope(*this);
        layout_scene();
        if (!scope.open()) return {};
        scope.keep_surfaces();
        if (!gpu_ready_) {
            CpuEditorFrame frame;
            if (!rasterize_scene(frame, CpuPixelOrder::rgba)) return {};
            return render::HeadlessSurface::encode_png(
                {std::move(frame.pixels), frame.width, frame.height});
        }
        if (gpu_lost()) {  // the next paint replaces it
            repaint();
            return {};
        }
        auto& gpu = scope.gpu();
        auto& skia = scope.skia();
        if (!gpu.begin_frame()) return {};
        gpu_drew_in_window_ = true;
        auto* canvas = skia.begin_frame();
        // No drawable to wrap: settle the frame through the surface, so the
        // acquired drawable is not presented as ready and a retry is queued.
        const auto submitted = canvas ? (paint_scene(*canvas), skia.end_frame())
                                      : skia.last_frame_outcome();
        if (!scope.current()) {
            if (scope.open()) repaint();
            return {};
        }
        std::vector<uint8_t> pixels;
        uint32_t width = 0, height = 0;
        const bool ok = skia.read_current_rgba(pixels, width, height);
        // Present through the surface, so a failed native present is
        // reported and recovered like any other frame.
        const auto presented = skia.present_frame(gpu, submitted);
        if (render::settle_frame(presented).request_repaint) repaint();
        if (!ok) return {};
        return render::HeadlessSurface::encode_png({std::move(pixels), width, height});
    }

    // Layout and the views' own painting may run code that closes the editor,
    // changes its size or asks for a paint of its own.
    bool paint() {
        if (!hwnd_) return false;
        if (painting_) {
            needs_repaint_ = true;
            return false;
        }
        // An editor attached from inside a paint has no surface yet: the window
        // cannot have a second one while that paint still draws in the first.
        const auto alive = pointer_.alive_token();
        ensure_surface();
        if (!*alive || !hwnd_) return false;
#if SK_MILESTONE >= 160
        if (retry_.pending()) return false;
#endif
        if (gpu_lost()) {
            replace_lost_gpu();
            if (!*alive || !hwnd_) return false;
        }
        PaintScope scope(*this);
        layout_scene();
        if (!scope.open() || !hwnd_) return false;
        if (!cpu_paint_ && !gpu_ready_) {
            // Layout attached the editor elsewhere. The next paint makes its
            // surface; this one has not failed, so there is nothing to retry.
            repaint();
            return false;
        }
        scope.keep_surfaces();
#if SK_MILESTONE >= 160
        // Seed from this attempt, never from a previous Skia frame.
        attempt_outcome_ = render::FrameOutcome::failed;
        const bool reached_output = paint_once(scope);
        if (!scope.current()) {
            if (scope.open()) repaint();
            return false;
        }
        if (is_attached()) retry_.finish(attempt_outcome_, render::FrameRetry::Clock::now());
        if (retry_.pending() && !SetTimer(hwnd_, retry_timer_id, 300, nullptr))
            retry_.cancel();
        // A lost GPU is replaced before the next frame, so frames that still
        // fail after the last retry mean that the GPU is not coming back.
        if (!reached_output && gpu_ready_ && is_attached() && !retry_.pending()) {
            runtime::log_warn("[plugin-gpu-host] gpu frames keep failing falling_back=cpu-paint");
            retry_.cancel();
            paint_on_cpu();
            if (scope.open()) repaint();
        }
        return reached_output;
    }

    bool paint_once(const PaintScope& scope) {
#endif
        if (cpu_paint_) {
            const bool reached = present_cpu_frame();
            if (!reached || !scope.current()) return false;
#if SK_MILESTONE >= 160
            attempt_outcome_ = render::FrameOutcome::presented;
#endif
            clear_pending_dirty();
            return true;
        }
        // VELLUM_TEST_PLUGIN_GPU_FRAMES_FAIL=1 makes GPU frames fail, for tests.
        if (!gpu_ready_ || environment_is("VELLUM_TEST_PLUGIN_GPU_FRAMES_FAIL", "1") ||
            !scope.gpu().begin_frame())
            return false;
        gpu_drew_in_window_ = true;
        auto& gpu = scope.gpu();
        auto& skia = scope.skia();
        auto* canvas = skia.begin_frame();
        if (!canvas) {
#if SK_MILESTONE >= 160
            // Settle through the surface so the unwrapped drawable is
            // discarded and recovered, not presented as ready.
            attempt_outcome_ =
                skia.present_frame(gpu, skia.last_frame_outcome());
#else
            gpu.end_frame();
#endif
            return false;
        }
        paint_scene(*canvas);
        const auto drawn = skia.end_frame();
        if (!scope.current()) return false;
        auto outcome = skia.present_frame(gpu, drawn);
        // Dawn takes work for a lost GPU without an error, and shows nothing.
        if (gpu_lost()) outcome = render::FrameOutcome::failed;
        else gpu_loss_.frame_shown();
#if SK_MILESTONE >= 160
        attempt_outcome_ = outcome;
#endif
        if (render::settle_frame(outcome).retire_damage) clear_pending_dirty();
        return render::frame_reached_output(outcome);
    }

    static constexpr UINT_PTR retry_timer_id = 1;
    static constexpr UINT_PTR frame_timer_id = 2;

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
        guard_input([this] { paint(); });
#endif
    }

    void handle_paint_message() {
        needs_repaint_ = false;
        guard_input([this] { paint(); });
    }

    // One frame: scripts, hover, the clock and its animations, then a paint if
    // any of them changed what is shown. Every step may close the editor or
    // take it off its parent.
    void handle_frame_timer() {
        // A callback that runs its own message loop must not start another frame.
        if (in_frame_ || !frames_running_) return;
        const bool visible = IsWindowVisible(hwnd_);
        // A program may keep many editors open and show one.
        if (!visible && caches_in_use_) release_gpu_caches();
        else continue_release();
        if (!visible) {
            frame_pump_.note_frame_skipped();
            return;
        }
        const auto alive = pointer_.alive_token();
        in_frame_ = true;
        guard_input([this] { run_frame(); });
        if (*alive) in_frame_ = false;
    }

    void continue_release() {
        if (!release_due_ || painting_) return;
        // Asked first: a frame that ends during the release may leave some.
        release_due_ = skia_ && skia_->gpu_frames_in_flight() > 0;
        if (skia_) skia_->trim_gpu_resources(render::SkiaSurface::TrimLevel::everything());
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
        // An editor that shows nothing new has to notice a lost GPU as well.
        needs_repaint_ = needs_repaint_ || owed || gpu_lost();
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
        const bool captured = pointer_.press(point, button, mouse_modifiers(wparam), clicks);
        if (!*alive) return;
        // A callback may have pumped the release already.
        if (captured && pointer_.button() != MouseButton::none) {
            owns_capture_ = true;
            SetCapture(hwnd_);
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
        const float steps = win_input::wheel_steps(static_cast<uint32_t>(wparam), horizontal);
        const auto distance = win_input::user_wheel_distance(horizontal);
        const auto alive = pointer_.alive_token();
        deliver_mouse_wheel(root_, root_point(position.x, position.y), horizontal ? steps : 0.0f,
                            horizontal ? 0.0f : steps,
                            WheelAttributes{mouse_modifiers(wparam), /*precise=*/false,
                                            distance.pixels_per_step, distance.by_page},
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
        // TranslateMessage has already queued this press's characters, so they
        // arrive before the next key message.
        ignore_characters_ = down;
        const auto alive = pointer_.alive_token();
        const uint16_t modifiers =
            win_input::without_alt_gr(keyboard_modifiers(), key_down(VK_RMENU));
        // The input method had this key's press, so nobody else gets its release.
        const size_t physical = physical_key(lparam);
        const bool input_method_had_it = !down && input_method_keys_.test(physical);
        input_method_keys_.reset(physical);
        if (win_input::is_modifier_key(key)) {
            const bool delivered = deliver_modifier_keys_changed(root_, modifiers);
            if (!*alive) return;
            if (delivered) repaint();
            if (!input_method_had_it) forward_key(message, wparam, lparam);
            return;
        }
        const bool system = message == WM_SYSKEYDOWN || message == WM_SYSKEYUP;
        PluginKeyOffer offer;
        offer.key = {win_input::key_code_from_virtual_key(key), modifiers, down,
                     is_repeat(lparam)};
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
            ignore_characters_ = answer != PluginKeyDisposition::insert_as_text;
            if (answer == PluginKeyDisposition::forward_to_host)
                forward_key(message, wparam, lparam);
        }
        if (!*alive) return;
        show_input();
        sync_keyboard();
    }

    // Typed text, and text an input method has committed.
    void handle_character(WPARAM wparam) {
        if (ignore_characters_) {
            characters_.reset();
            return;
        }
        const std::u16string units = characters_.push(static_cast<char16_t>(wparam));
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
        ignore_characters_ = false;
        if (wparam != VK_PROCESSKEY) return;
        const bool down = message == WM_KEYDOWN || message == WM_SYSKEYDOWN;
        // A repeat says nothing about who had the press: the host application
        // may hold a key from before the text field took the keyboard.
        if (down && is_repeat(lparam)) return;
        input_method_keys_.set(physical_key(lparam), down);
    }

    // The keyboard went to another window: a text field left open would
    // otherwise take it straight back.
    void handle_focus_lost() {
        kept_keys_.reset();
        input_method_keys_.reset();
        characters_.reset();
        if (std::exchange(returning_keyboard_, false)) return;
        previous_focus_ = nullptr;
        const auto alive = pointer_.alive_token();
        if (end_editor_key_input(root_) && *alive) repaint();
    }

    bool needs_keyboard() const {
        return !input_stopped() && (!shares_keyboard_ || editor_needs_keyboard(root_));
    }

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

    void handle_window_closing() { drops_.close(); }

    void handle_window_destroyed() {
        cancel_retry();
        owns_capture_ = false;
        hwnd_ = nullptr;
        cpu_window_ = nullptr;
        accessibility_.release();
        // Last, since views hear that their press, the surface and the clock are
        // gone, and may close the editor.
        const auto alive = pointer_.alive_token();
        guard_input([this] { lose_pointer(); });
        if (*alive) guard_input([this] { release_gpu(GpuSurfaceState::unavailable); });
        if (*alive) guard_input([this] { stop_frames(); });
    }

    bool is_destroying() const { return destroying_; }

protected:
    bool supports_stop_input() const noexcept override { return true; }

private:
    bool has_design_viewport() const {
        return design_width_ > 0.0f && design_height_ > 0.0f;
    }

    // Just under the 15.6 ms that Windows counts in unless a program asks for
    // finer timers; 16 would wait for the second count.
    static constexpr UINT frame_interval_ms = 15;

    void start_frames() {
        if (frames_running_ || !is_attached()) return;
        frames_running_ = SetTimer(hwnd_, frame_timer_id, frame_interval_ms, nullptr) != 0;
        frame_pump_.suspend();
        if (!root_.frame_clock()) root_.set_frame_clock(&frame_clock_);
    }

    void stop_frames() {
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

    // The scan code and the extended-key bit.
    static size_t physical_key(LPARAM lparam) { return (lparam >> 16) & 0x1FF; }
    static bool is_repeat(LPARAM lparam) { return (lparam & (LPARAM{1} << 30)) != 0; }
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

    // Observers hear that the surface is gone while it still exists, and one of
    // them may close the editor. Returns whether it is still open.
    bool release_gpu(GpuSurfaceState next) {
        const auto alive = pointer_.alive_token();
        publish_gpu_surface(nullptr, next);
        if (!*alive) return false;
        gpu_ready_ = false;
        gpu_device_ = {};
        skia_.reset();
        gpu_.reset();
        return true;
    }

    // A window under another parent starts over, with the GPU if the editor
    // wants it: another monitor may be another adapter's, and a driver that had
    // failed may be back.
    bool forget_presentation() {
        if (!use_gpu_) return true;
        cancel_retry();
        if (!release_gpu(GpuSurfaceState::pending)) return false;
        gpu_loss_.reset();
        if (HWND window = std::exchange(cpu_window_, nullptr)) DestroyWindow(window);
        cpu_paint_ = false;
        return true;
    }

    // From here on this window shows frames drawn in memory, and nobody is left
    // waiting for a GPU surface.
    void paint_on_cpu() {
        cpu_paint_ = true;
        if (release_gpu(GpuSurfaceState::unavailable)) gpu_notice_.show(root_);
    }

    // A driver that was reset or updated, or a GPU that was taken away.
    bool gpu_lost() const { return gpu_ready_ && gpu_device_.is_lost(); }

    // The window can have one swap chain, so the old one goes first.
    void replace_lost_gpu() {
        if (!gpu_loss_.may_restart()) {
            runtime::log_warn("[plugin-gpu-host] gpu lost again falling_back=cpu-paint");
            paint_on_cpu();
            return;
        }
        runtime::log_warn("[plugin-gpu-host] gpu lost starting=new-surface");
        if (release_gpu(GpuSurfaceState::pending)) ensure_surface();
    }

    void ensure_surface() {
        if (gpu_ready_ || cpu_paint_ || painting_ || !is_attached()) return;
        if (create_surface()) {
            const auto alive = pointer_.alive_token();
            gpu_ready_ = true;
            publish_gpu_surface(gpu_.get(), GpuSurfaceState::ready);
            if (*alive) gpu_notice_.hide(root_);
            return;
        }
        paint_on_cpu();
    }

    bool create_surface() {
        // VELLUM_TEST_PLUGIN_GPU_INIT_FAILS makes the GPU fail to start, for
        // tests: `1` before there is a device, `after-surface` once it has one.
        constexpr const char* init_fails = "VELLUM_TEST_PLUGIN_GPU_INIT_FAILS";
        if (environment_is(init_fails, "1")) return false;
        std::string proc_error;
        if (!render::ensure_editor_dawn_procs(&proc_error)) {
            report_gpu_failure("Dawn is not available: " + proc_error);
            return false;
        }
        gpu_ = render::GpuSurface::create_dawn();
        if (!gpu_) {
            report_gpu_failure("this build has no Dawn device");
            return false;
        }
        render::GpuSurface::Config config;
        config.width = window_.native_width();
        config.height = window_.native_height();
        config.vsync = present_policy_ == PresentPolicy::vsync;
        config.enable_gpu_timing = enable_gpu_timing_;
        config.backend_preference =
            render::GpuSurface::AdapterBackendPreference::d3d12;
        config.native_surface_handle = hwnd_;
        if (!gpu_->initialize(config) || environment_is(init_fails, "after-surface")) {
            report_gpu_failure("the D3D12 surface did not initialize");
            return false;
        }
        // Windows without a GPU driver offers one emulated on the CPU, which is
        // slower than drawing there directly. A root that needs the GPU gets it
        // anyway: drawing directly would leave parts of it out.
        if (!root_.requires_gpu_host() &&
            win_render::prefer_raster(gpu_->adapter_info(),
                                      environment_is("VELLUM_WINDOWS_ALLOW_SOFTWARE_GPU", "1"))) {
            runtime::log_info("[plugin-gpu-host] software adapter painting=cpu");
            return false;
        }
        render::SkiaSurface::Config skia_config;
        skia_config.width = window_.width();
        skia_config.height = window_.height();
        skia_config.scale_factor = window_.scale();
        skia_ = render::SkiaSurface::create(*gpu_, skia_config);
        if (!skia_ || !skia_->is_available()) {
            report_gpu_failure("Skia could not draw on the surface");
            return false;
        }
        auto device = render::GpuDevice::from_surface(*gpu_);
        if (!device) {
            report_gpu_failure(device.error().message);
            return false;
        }
        gpu_device_ = std::move(device).value();
        return true;
    }

    // An editor tries again under another parent; say each reason once.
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

    // Before a frame begins, so that a layout callback finds none open.
    void layout_scene() {
        if (!has_design_viewport() || !root_presentation_allowed()) return;
        root_.set_bounds({0, 0, design_width_, design_height_});
        root_.layout_children_if_needed();
    }

    bool rasterize_scene(CpuEditorFrame& frame, CpuPixelOrder order) {
        const auto alive = pointer_.alive_token();
        if (!cpu_layers_) cpu_layers_ = canvas::SkiaCanvas::create_retained_layer_store();
        return paint_cpu_editor_frame(frame, window_.native_width(), window_.native_height(),
                                      window_.scale(), order, cpu_layers_,
                                      [this](canvas::Canvas& canvas) { paint_scene(canvas); }) &&
               *alive;
    }

    bool present_cpu_frame() {
        // The editor may be gone after this, so it paints into a local.
        CpuEditorFrame frame = std::move(cpu_frame_);
        if (!rasterize_scene(frame, CpuPixelOrder::bgra) || !cpu_paint_) return false;
        bool reached = false;
        const HWND window = cpu_paint_window();
        if (const HDC dc = window ? GetDC(window) : nullptr) {
            const int width = static_cast<int>(frame.width);
            const int height = static_cast<int>(frame.height);
            BITMAPINFO info{};
            info.bmiHeader.biSize = sizeof(info.bmiHeader);
            info.bmiHeader.biWidth = width;
            info.bmiHeader.biHeight = -height;  // rows from the top
            info.bmiHeader.biPlanes = 1;
            info.bmiHeader.biBitCount = 32;
            info.bmiHeader.biCompression = BI_RGB;
            reached = SetDIBitsToDevice(dc, 0, 0, frame.width, frame.height, 0, 0, 0, frame.height,
                                        frame.pixels.data(), &info, DIB_RGB_COLORS) > 0;
            ReleaseDC(window, dc);
        }
        cpu_frame_ = std::move(frame);
        return reached;
    }

    // Windows shows no ordinary drawing in a window that a GPU swap chain has
    // presented to, not even after the swap chain is gone. Such a window gets a
    // child that covers it. Pointer messages pass through to this window.
    HWND cpu_paint_window() {
        if (!gpu_drew_in_window_) return hwnd_;
        if (!cpu_window_ && register_cpu_window_class())
            cpu_window_ = CreateWindowExW(0, L"VellumPluginEditorCpuFrameWin32", L"",
                                          WS_CHILD | WS_VISIBLE, 0, 0, 1, 1, hwnd_, nullptr,
                                          GetModuleHandleW(nullptr), this);
        if (cpu_window_)
            SetWindowPos(cpu_window_, HWND_TOP, 0, 0, static_cast<int>(window_.native_width()),
                         static_cast<int>(window_.native_height()), SWP_NOACTIVATE);
        return cpu_window_;
    }

    void paint_scene(canvas::Canvas& canvas) {
        canvas.set_fill_color(canvas::Color::hex(background_rgb_));
        canvas.fill_rect(0, 0, window_.exact_width(), window_.exact_height());
        if (!root_presentation_allowed()) return;
        float sx, sy, tx, ty;
        if (!design_viewport_transform(sx, sy, tx, ty)) {
            root_.paint_all(canvas);
            return;
        }
        const int saved = canvas.save_count();
        canvas.save();
        canvas.translate(tx, ty);
        canvas.scale(sx, sy);
        root_.paint_all(canvas);
        canvas.restore_to_count(saved);
    }

#if SK_MILESTONE >= 160
    render::FrameRetry retry_;
    render::FrameOutcome attempt_outcome_ = render::FrameOutcome::failed;
#endif
    View& root_;
    HWND hwnd_ = nullptr;
    AccessibilityRegistration accessibility_;
    HostWindowScale window_;
    bool scale_from_caller_ = false;
    bool sizing_window_ = false;
    std::function<void(uint32_t, uint32_t)> resize_callback_;
    HostPointerSession pointer_{root_};
    HoverCursorTracker hover_cursor_;
    win_drop::DropRegistration drops_;
    ClickCounter clicks_;
    bool owns_capture_ = false;
    bool tracking_leave_ = false;
    HWND previous_focus_ = nullptr;
    bool returning_keyboard_ = false;
    // Virtual keys whose press the editor kept and whose release is due.
    std::bitset<256> kept_keys_;
    // Physical keys whose press an input method took and whose release is due.
    std::bitset<512> input_method_keys_;
    win_input::CharacterInput characters_;
    FrameClock frame_clock_;
    HostFramePump frame_pump_;
    std::function<void()> idle_callback_;
    bool frames_running_ = false;
    bool in_frame_ = false;
    bool needs_repaint_ = false;
    uint16_t drag_modifiers_ = 0;
    bool ignore_characters_ = false;
    uint32_t background_rgb_ = kEditorHostClearRgb;
    bool use_gpu_ = false;
    bool gpu_ready_ = false;
    std::string gpu_failure_;
    bool cpu_paint_ = false;
    bool painting_ = false;
    bool caches_in_use_ = false;  // since the last release
    bool release_due_ = false;
    bool gpu_drew_in_window_ = false;
    HWND cpu_window_ = nullptr;
    CpuEditorFrame cpu_frame_;
    std::shared_ptr<canvas::SkiaCanvas::RetainedLayerStore> cpu_layers_;
    GpuUnavailableNotice gpu_notice_;
    bool destroying_ = false;
    PresentPolicy present_policy_ = PresentPolicy::nonblocking;
    bool enable_gpu_timing_ = false;
    bool shares_keyboard_ = true;
    float design_width_ = 0.0f;
    float design_height_ = 0.0f;
    bool design_top_align_ = false;
    // Shared with a paint in progress; see PaintScope.
    std::shared_ptr<render::GpuSurface> gpu_;
    std::shared_ptr<render::SkiaSurface> skia_;
    render::GpuDevice gpu_device_;  // gpu_'s, to ask whether it was lost
    render::GpuLossRecovery gpu_loss_;
};

// The window over one that the GPU has drawn in; see cpu_paint_window().
LRESULT CALLBACK cpu_window_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message == WM_NCCREATE)
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(
            reinterpret_cast<const CREATESTRUCTW*>(lparam)->lpCreateParams));
    switch (message) {
    case WM_NCHITTEST:
        return HTTRANSPARENT;
    case WM_ERASEBKGND:
        return 1;
    case WM_PAINT:
        ValidateRect(hwnd, nullptr);
        if (auto* host = reinterpret_cast<WinPluginViewHost*>(
                GetWindowLongPtrW(hwnd, GWLP_USERDATA)); host && !host->is_destroying())
            host->repaint();
        return 0;
    default:
        return DefWindowProcW(hwnd, message, wparam, lparam);
    }
}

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
        switch (message) {
        case WM_GETOBJECT:
            if (const auto result = host->handle_get_object(hwnd, wparam, lparam))
                return result;
            break;
        case WM_PAINT: {
            // Ended first: until then drawing is clipped to the part that was
            // uncovered, and a frame may show changes anywhere.
            PAINTSTRUCT paint{};
            BeginPaint(hwnd, &paint);
            EndPaint(hwnd, &paint);
            host->handle_paint_message();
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
        case WM_ERASEBKGND:
            return 1;
        case WM_DESTROY:
            host->handle_window_closing();
            break;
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
            host->guard_input([&] { host->handle_character(wparam); });
            return 0;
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
