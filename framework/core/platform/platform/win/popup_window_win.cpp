// Owned Win32 popups keep screen positions in pixels and sizes in points.
#include <vellum/platform/popup_window.hpp>
#include <vellum/platform/win32_sane.hpp>

#include <commctrl.h>
#include <algorithm>
#include <cmath>
#include <cwchar>
#include <optional>
#include <utility>
#include <vector>

namespace vellum::platform {
namespace {
LRESULT CALLBACK popup_proc(HWND, UINT, WPARAM, LPARAM);
LRESULT CALLBACK owner_proc(HWND, UINT, WPARAM, LPARAM, UINT_PTR, DWORD_PTR);
LRESULT CALLBACK message_hook(int, WPARAM, LPARAM);

thread_local std::vector<std::weak_ptr<PopupWindow::Impl>> popups;
thread_local HHOOK message_monitor = nullptr;

float scale_for(HWND window) noexcept {
    const UINT dpi = GetDpiForWindow(window);
    return static_cast<float>(dpi ? dpi : 96) / 96.0f;
}

struct PixelCoordinates {
    DPI_AWARENESS_CONTEXT previous = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    ~PixelCoordinates() { if (previous) SetThreadDpiAwarenessContext(previous); }
};

bool contains(HWND root, HWND child) {
    return root && child && (root == child || IsChild(root, child));
}
} // namespace

struct PopupWindow::Impl : std::enable_shared_from_this<PopupWindow::Impl> {
    PopupWindowOptions options;
    std::function<void(PopupDismissReason)> on_dismiss;
    MainThreadScope* scope = nullptr;
    MainThreadScope::Handle handle;
    std::uint64_t teardown_id = 0;
    HWND parent = nullptr, owner = nullptr, window = nullptr, content = nullptr;
    HMODULE module = nullptr;
    wchar_t class_name[96]{};
    ATOM window_class = 0;
    float scale = 1;
    int key_reclaims = 0;
    bool open = false, dismiss_pending = false, destroying = false, placing = false, owner_watched = false;
    bool resign_pending = false;

    ~Impl() { dismiss(std::nullopt); }

    bool register_class() {
        if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                                GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                                reinterpret_cast<LPCWSTR>(&popup_proc), &module))
            return false;
        // Each live instance owns its class; no other DLL can reuse its procedure.
        std::swprintf(class_name, 96, L"VellumPopup_%p_%p", static_cast<void*>(module),
                      static_cast<void*>(this));
        WNDCLASSEXW cls{sizeof(cls)};
        cls.hInstance = module;
        cls.lpfnWndProc = popup_proc;
        cls.lpszClassName = class_name;
        cls.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        window_class = RegisterClassExW(&cls);
        return window_class != 0;
    }

    PopupRect anchor_on_screen() const {
        const float parent_scale = scale_for(parent);
        POINT point{static_cast<LONG>(std::lround(options.anchor.x * parent_scale)),
                    static_cast<LONG>(std::lround(options.anchor.y * parent_scale))};
        ClientToScreen(parent, &point);
        return {static_cast<float>(point.x), static_cast<float>(point.y),
                options.anchor.width * parent_scale, options.anchor.height * parent_scale};
    }

    void place() {
        if (!window || !IsWindow(parent) || placing) return;
        placing = true;
        PixelCoordinates pixels;
        const auto anchor = anchor_on_screen();
        RECT probe{static_cast<LONG>(anchor.x), static_cast<LONG>(anchor.y),
                   static_cast<LONG>(anchor.x + anchor.width),
                   static_cast<LONG>(anchor.y + anchor.height)};
        MONITORINFO info{sizeof(info)};
        if (GetMonitorInfoW(MonitorFromRect(&probe, MONITOR_DEFAULTTONEAREST), &info)) {
            // Move hidden first so GetDpiForWindow measures the destination monitor.
            SetWindowPos(window, nullptr, probe.left, probe.top, 0, 0,
                         SWP_NOACTIVATE | SWP_NOSIZE | SWP_NOZORDER);
            scale = scale_for(window);
            const PopupRect work{static_cast<float>(info.rcWork.left),
                                 static_cast<float>(info.rcWork.top),
                                 static_cast<float>(info.rcWork.right - info.rcWork.left),
                                 static_cast<float>(info.rcWork.bottom - info.rcWork.top)};
            const auto frame = place_popup(anchor, options.width * scale,
                                           options.height * scale, work, options.placement);
            const int width = static_cast<int>(std::lround(frame.width));
            const int height = static_cast<int>(std::lround(frame.height));
            SetWindowPos(window, HWND_TOP, static_cast<int>(std::lround(frame.x)),
                         static_cast<int>(std::lround(frame.y)), width, height, SWP_NOACTIVATE);
            SetWindowPos(content, nullptr, 0, 0, width, height, SWP_NOACTIVATE | SWP_NOZORDER);
        }
        placing = false;
    }

    void dismiss(std::optional<PopupDismissReason> reason) {
        const bool was_open = std::exchange(open, false) || std::exchange(dismiss_pending, false);
        if (destroying) return;
        destroying = true;
        if (owner_watched) {
            RemoveWindowSubclass(owner, owner_proc, reinterpret_cast<UINT_PTR>(this));
            owner_watched = false;
        }
        if (window) {
            // Clear the raw pointer before the last shared owner can be destroyed.
            SetWindowLongPtrW(window, GWLP_USERDATA, 0);
            DestroyWindow(window);
            window = content = nullptr;
        }
        if (window_class) {
            UnregisterClassW(class_name, module);
            window_class = 0;
        }
        std::erase_if(popups, [this](const auto& weak) {
            const auto p = weak.lock();
            return !p || p.get() == this;
        });
        if (popups.empty() && message_monitor)
            UnhookWindowsHookEx(std::exchange(message_monitor, nullptr));
        if (teardown_id && handle.alive()) scope->remove_teardown(teardown_id);
        teardown_id = 0;
        destroying = false;
        if (was_open && reason && on_dismiss) {
            auto report = std::move(on_dismiss);
            handle.post([report = std::move(report), why = *reason, parent_window = owner] {
                // Destroying the active owner deactivates it before WM_DESTROY,
                // so the lost focus was only the parent closing.
                report(why == PopupDismissReason::focus_lost && !IsWindow(parent_window)
                           ? PopupDismissReason::parent_closed : why);
            });
        }
    }

    void after_resign_key() {
        if (!open || resign_pending) return;
        resign_pending = true;
        std::weak_ptr<Impl> weak = weak_from_this();
        if (!handle.post([weak] {
            auto self = weak.lock();
            if (!self || !self->open) return;
            self->resign_pending = false;
            HWND focus = GetFocus();
            const bool in_popup = contains(self->window, focus);
            const bool in_parent = contains(self->owner, focus);
            if (!self->options.takes_key_focus && in_parent) return;
            switch (popup_resign_action(in_popup, in_parent, self->key_reclaims)) {
            case PopupResignAction::stay_open: return;
            case PopupResignAction::take_key_back:
                ++self->key_reclaims;
                self->take_key();
                return;
            case PopupResignAction::close_focus_lost:
                self->dismiss(PopupDismissReason::focus_lost);
                return;
            }
        })) dismiss(PopupDismissReason::focus_lost);
    }

    void take_key() {
        SetFocus(window);
        // Keep the editor's title bar drawn active while its owned popup has keys.
        SendMessageW(owner, WM_NCACTIVATE, TRUE, 0);
    }
};

namespace {
std::shared_ptr<PopupWindow::Impl> top_popup() {
    for (auto it = popups.rbegin(); it != popups.rend(); ++it)
        if (auto p = it->lock(); p && p->open) return p;
    return {};
}

// The screen point of a button press, or nothing for any other message. MSG::pt
// is the cursor when the message was queued, which a posted click need not match.
std::optional<POINT> pressed_at(const MSG& msg) {
    POINT point{static_cast<short>(LOWORD(msg.lParam)), static_cast<short>(HIWORD(msg.lParam))};
    switch (msg.message) {
    case WM_LBUTTONDOWN: case WM_RBUTTONDOWN: case WM_MBUTTONDOWN: case WM_XBUTTONDOWN:
    // The second press of a quick pair arrives as a double click only.
    case WM_LBUTTONDBLCLK: case WM_RBUTTONDBLCLK: case WM_MBUTTONDBLCLK: case WM_XBUTTONDBLCLK:
        ClientToScreen(msg.hwnd, &point);
        return point;
    case WM_NCLBUTTONDOWN: case WM_NCRBUTTONDOWN: case WM_NCMBUTTONDOWN: case WM_NCXBUTTONDOWN:
    case WM_NCLBUTTONDBLCLK: case WM_NCRBUTTONDBLCLK: case WM_NCMBUTTONDBLCLK: case WM_NCXBUTTONDBLCLK:
        return point;
    default: return std::nullopt;
    }
}

bool in_a_popup(HWND target, POINT point) {
    return std::any_of(popups.begin(), popups.end(), [&](const auto& weak) {
        const auto p = weak.lock();
        RECT bounds{};
        return p && p->open && contains(p->window, target) &&
               GetWindowRect(p->window, &bounds) && PtInRect(&bounds, point);
    });
}

// Sees each message as this thread takes it from the queue. The popup takes no
// mouse capture, so a child of content_view() still gets its own clicks.
LRESULT CALLBACK message_hook(int code, WPARAM removal, LPARAM data) {
    if (code == HC_ACTION && removal == PM_REMOVE) {
        auto& msg = *reinterpret_cast<MSG*>(data);
        if (auto self = top_popup()) {
            std::optional<PopupDismissReason> reason;
            if (msg.message == WM_KEYDOWN && msg.wParam == VK_ESCAPE &&
                contains(self->window, msg.hwnd))
                reason = PopupDismissReason::escape;
            else if (const auto point = pressed_at(msg); point && !in_a_popup(msg.hwnd, *point))
                reason = PopupDismissReason::outside_click;
            if (reason) {
                msg.message = WM_NULL; // Consumed: neither the editor nor the host gets it.
                self->dismiss(reason);
                return 0;
            }
        }
    }
    return CallNextHookEx(nullptr, code, removal, data);
}

LRESULT CALLBACK owner_proc(HWND window, UINT message, WPARAM wp, LPARAM lp,
                            UINT_PTR, DWORD_PTR data) {
    auto self = reinterpret_cast<PopupWindow::Impl*>(data)->shared_from_this();
    if (message == WM_DESTROY) self->dismiss(PopupDismissReason::parent_closed);
    else if (message == WM_WINDOWPOSCHANGED) self->place();
    else if (message == WM_ACTIVATEAPP && !wp) self->dismiss(PopupDismissReason::focus_lost);
    else if (message == WM_ACTIVATE && LOWORD(wp) == WA_INACTIVE) self->after_resign_key();
    return DefSubclassProc(window, message, wp, lp);
}

LRESULT CALLBACK popup_proc(HWND window, UINT message, WPARAM wp, LPARAM lp) {
    auto* raw = reinterpret_cast<PopupWindow::Impl*>(GetWindowLongPtrW(window, GWLP_USERDATA));
    if (message == WM_NCCREATE) {
        raw = static_cast<PopupWindow::Impl*>(reinterpret_cast<CREATESTRUCTW*>(lp)->lpCreateParams);
        SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(raw));
        raw->window = window;
    }
    // Destruction clears USERDATA before releasing the instance's last owner.
    auto self = raw ? raw->shared_from_this() : nullptr;
    if (!self) return DefWindowProcW(window, message, wp, lp);
    switch (message) {
    case WM_MOUSEACTIVATE: return MA_NOACTIVATE;
    case WM_KEYDOWN:
        if (wp == VK_ESCAPE) { self->dismiss(PopupDismissReason::escape); return 0; }
        break;
    case WM_KILLFOCUS: self->after_resign_key(); break;
    case WM_ACTIVATEAPP:
        if (!wp) self->dismiss(PopupDismissReason::focus_lost);
        break;
    case WM_DPICHANGED: self->place(); return 0;
    case WM_NCDESTROY:
        SetWindowLongPtrW(window, GWLP_USERDATA, 0);
        self->window = self->content = nullptr;
        self->dismiss_pending = self->open;
        self->open = false;
        // Defer twice so an owner WM_DESTROY can establish parent_closed before
        // the native window's single dismissal report is selected.
        self->handle.post([self] {
            self->handle.post([self] {
                self->dismiss(IsWindow(self->owner) ? PopupDismissReason::client
                                                    : PopupDismissReason::parent_closed);
            });
        });
        break;
    default: break;
    }
    return DefWindowProcW(window, message, wp, lp);
}
} // namespace

PopupWindow::PopupWindow(std::shared_ptr<Impl> impl) : impl_(std::move(impl)) {}
PopupWindow::~PopupWindow() { impl_->dismiss(std::nullopt); }

std::unique_ptr<PopupWindow> PopupWindow::open(MainThreadScope& scope,
    const PopupWindowOptions& options, std::function<void(PopupDismissReason)> on_dismiss) {
    PixelCoordinates pixels;
    HWND parent = static_cast<HWND>(options.view);
    if (!IsWindow(parent) || !scope.handle().alive() ||
        GetWindowThreadProcessId(parent, nullptr) != GetCurrentThreadId()) return nullptr;
    auto impl = std::make_shared<Impl>();
    impl->options = options;
    impl->on_dismiss = std::move(on_dismiss);
    impl->scope = &scope;
    impl->handle = scope.handle();
    impl->parent = parent;
    impl->owner = GetAncestor(parent, GA_ROOT);
    if (!impl->register_class()) return nullptr;
    impl->window = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, impl->class_name,
        L"Popup", WS_POPUP, 0, 0, 0, 0, impl->owner, nullptr, impl->module, impl.get());
    if (!impl->window) return nullptr;
    impl->content = CreateWindowExW(0, L"STATIC", L"", WS_CHILD | WS_VISIBLE,
        0, 0, 0, 0, impl->window, nullptr, impl->module, nullptr);
    if (!impl->content) return nullptr;
    impl->owner_watched = SetWindowSubclass(impl->owner, owner_proc,
        reinterpret_cast<UINT_PTR>(impl.get()), reinterpret_cast<DWORD_PTR>(impl.get())) != FALSE;
    if (!impl->owner_watched) return nullptr;
    if (!message_monitor)
        message_monitor = SetWindowsHookExW(WH_GETMESSAGE, message_hook, nullptr, GetCurrentThreadId());
    if (!message_monitor) return nullptr;
    popups.push_back(impl);
    std::weak_ptr<Impl> weak = impl;
    impl->teardown_id = scope.add_teardown([weak] {
        if (auto self = weak.lock()) self->dismiss(std::nullopt);
    });
    impl->place();
    impl->open = true;
    ShowWindow(impl->window, SW_SHOWNOACTIVATE);
    if (impl->open && options.takes_key_focus) impl->take_key();
    return std::unique_ptr<PopupWindow>(new PopupWindow(std::move(impl)));
}

NativeViewHandle PopupWindow::content_view() const { return impl_->content; }
NativeWindowHandle PopupWindow::native_window() const { return impl_->window; }
void PopupWindow::set_size(float width, float height) {
    impl_->options.width = width;
    impl_->options.height = height;
    if (impl_->open) impl_->place();
}
void PopupWindow::close() { impl_->dismiss(PopupDismissReason::client); }
bool PopupWindow::is_open() const { return impl_->open; }
PopupRect PopupWindow::screen_frame() const {
    PixelCoordinates pixels;
    RECT rect{};
    if (!impl_->window || !GetWindowRect(impl_->window, &rect)) return {};
    return {rect.left / impl_->scale, rect.top / impl_->scale,
            (rect.right - rect.left) / impl_->scale, (rect.bottom - rect.top) / impl_->scale};
}
float PopupWindow::backing_scale() const { return impl_->scale; }
} // namespace vellum::platform
