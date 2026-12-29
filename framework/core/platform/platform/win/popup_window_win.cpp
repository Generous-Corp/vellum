// Windows popup window: an owned, non-activating Win32 popup positioned in
// the editor's monitor work area. The content is a child HWND so hosts can
// attach their native view or surface without a second top-level owner.

#include <vellum/platform/popup_window.hpp>
#include <vellum/platform/win32_sane.hpp>

#include <windowsx.h>

#include <algorithm>
#include <cmath>
#include <memory>
#include <optional>
#include <utility>

namespace vellum::platform {

struct PopupWindow::Impl;

namespace {

constexpr wchar_t kClassName[] = L"VellumPopupWindow";
constexpr UINT kDpiBase = 96;

float scale_for(HWND window) noexcept {
    const UINT dpi = GetDpiForWindow(window);
    return static_cast<float>(dpi == 0 ? kDpiBase : dpi) / static_cast<float>(kDpiBase);
}

POINT screen_point(HWND window, float x, float y, float scale) noexcept {
    POINT point{static_cast<LONG>(std::lround(x * scale)),
                static_cast<LONG>(std::lround(y * scale))};
    ClientToScreen(window, &point);
    return point;
}

PopupRect monitor_work_area(HWND parent, const PopupRect& anchor, float scale) noexcept {
    const POINT top_left = screen_point(parent, anchor.x, anchor.y, scale);
    const POINT bottom_right = screen_point(parent, anchor.x + anchor.width,
                                            anchor.y + anchor.height, scale);
    RECT probe{top_left.x, top_left.y, bottom_right.x, bottom_right.y};
    HMONITOR monitor = MonitorFromRect(&probe, MONITOR_DEFAULTTONEAREST);
    MONITORINFO info{sizeof(info)};
    if (monitor == nullptr || !GetMonitorInfoW(monitor, &info))
        return {};
    return {static_cast<float>(info.rcWork.left) / scale,
            static_cast<float>(info.rcWork.top) / scale,
            static_cast<float>(info.rcWork.right - info.rcWork.left) / scale,
            static_cast<float>(info.rcWork.bottom - info.rcWork.top) / scale};
}

LRESULT CALLBACK popup_proc(HWND, UINT, WPARAM, LPARAM);

ATOM register_popup_class() noexcept {
    static ATOM atom = [] {
        WNDCLASSEXW cls{sizeof(cls)};
        cls.hInstance = GetModuleHandleW(nullptr);
        cls.lpfnWndProc = popup_proc;
        cls.lpszClassName = kClassName;
        cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        return RegisterClassExW(&cls);
    }();
    return atom;
}

} // namespace

struct PopupWindow::Impl : std::enable_shared_from_this<PopupWindow::Impl> {
    PopupWindowOptions options;
    std::function<void(PopupDismissReason)> on_dismiss;
    MainThreadScope* scope = nullptr;
    MainThreadScope::Handle handle;
    std::uint64_t teardown_id = 0;
    HWND parent = nullptr;
    HWND window = nullptr;
    HWND content = nullptr;
    float scale = 1.0f;
    bool open = false;
    bool destroying = false;

    ~Impl() {
        dismiss(std::nullopt);
    }

    PopupRect anchor_on_screen() const noexcept {
        RECT client{};
        if (!GetClientRect(parent, &client))
            return {};
        const POINT top_left = screen_point(parent, options.anchor.x, options.anchor.y, scale);
        const POINT bottom_right = screen_point(parent, options.anchor.x + options.anchor.width,
                                                options.anchor.y + options.anchor.height, scale);
        return {static_cast<float>(top_left.x) / scale,
                static_cast<float>(top_left.y) / scale,
                static_cast<float>(bottom_right.x - top_left.x) / scale,
                static_cast<float>(bottom_right.y - top_left.y) / scale};
    }

    void place() {
        if (window == nullptr || parent == nullptr)
            return;
        const PopupRect frame = place_popup(anchor_on_screen(), options.width, options.height,
                                            monitor_work_area(parent, options.anchor, scale),
                                            options.placement);
        const int x = static_cast<int>(std::lround(frame.x * scale));
        const int y = static_cast<int>(std::lround(frame.y * scale));
        const int width = static_cast<int>(std::lround(frame.width * scale));
        const int height = static_cast<int>(std::lround(frame.height * scale));
        SetWindowPos(window, HWND_TOP, x, y, width, height,
                     SWP_NOACTIVATE | SWP_SHOWWINDOW);
    }

    void dismiss(std::optional<PopupDismissReason> reason) {
        if (!open && window == nullptr)
            return;
        const bool was_open = open;
        open = false;
        if (window != nullptr && !destroying) {
            destroying = true;
            ReleaseCapture();
            DestroyWindow(window);
            window = nullptr;
            content = nullptr;
            destroying = false;
        }
        if (teardown_id != 0 && handle.alive())
            scope->remove_teardown(teardown_id);
        teardown_id = 0;
        if (was_open && reason && on_dismiss) {
            auto report = std::move(on_dismiss);
            on_dismiss = nullptr;
            report(*reason);
        }
    }

    void install_capture() {
        SetCapture(window);
    }
};

namespace {

LRESULT CALLBACK popup_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* impl = reinterpret_cast<PopupWindow::Impl*>(GetWindowLongPtrW(window, GWLP_USERDATA));
    if (message == WM_NCCREATE) {
        auto* create = reinterpret_cast<CREATESTRUCTW*>(lparam);
        impl = static_cast<PopupWindow::Impl*>(create->lpCreateParams);
        SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(impl));
        impl->window = window;
    }
    if (impl == nullptr)
        return DefWindowProcW(window, message, wparam, lparam);

    switch (message) {
    case WM_MOUSEACTIVATE:
        return MA_NOACTIVATE;
    case WM_LBUTTONDOWN:
    case WM_RBUTTONDOWN:
    case WM_MBUTTONDOWN: {
        POINT point{GET_X_LPARAM(lparam), GET_Y_LPARAM(lparam)};
        RECT client{};
        GetClientRect(window, &client);
        if (!PtInRect(&client, point)) {
            impl->dismiss(PopupDismissReason::outside_click);
            return 0;
        }
        break;
    }
    case WM_KEYDOWN:
        if (wparam == VK_ESCAPE) {
            impl->dismiss(PopupDismissReason::escape);
            return 0;
        }
        break;
    case WM_ACTIVATEAPP:
        if (wparam == FALSE && impl->open) {
            impl->dismiss(PopupDismissReason::focus_lost);
            return 0;
        }
        break;
    case WM_DPICHANGED:
        impl->scale = static_cast<float>(HIWORD(wparam)) / static_cast<float>(kDpiBase);
        impl->place();
        return 0;
    case WM_DESTROY:
        if (impl->open && !impl->destroying)
            impl->dismiss(IsWindow(impl->parent) ? PopupDismissReason::client
                                                 : PopupDismissReason::parent_closed);
        break;
    case WM_NCDESTROY:
        SetWindowLongPtrW(window, GWLP_USERDATA, 0);
        break;
    default:
        break;
    }
    return DefWindowProcW(window, message, wparam, lparam);
}

} // namespace

PopupWindow::PopupWindow(std::shared_ptr<Impl> impl) : impl_(std::move(impl)) {}
PopupWindow::~PopupWindow() = default;

std::unique_ptr<PopupWindow> PopupWindow::open(MainThreadScope& scope,
                                               const PopupWindowOptions& options,
                                               std::function<void(PopupDismissReason)> on_dismiss) {
    HWND parent = static_cast<HWND>(options.view);
    if (parent == nullptr || !IsWindow(parent) || !scope.handle().alive() ||
        register_popup_class() == 0)
        return nullptr;

    auto impl = std::make_shared<Impl>();
    impl->options = options;
    impl->on_dismiss = std::move(on_dismiss);
    impl->scope = &scope;
    impl->handle = scope.handle();
    impl->parent = parent;
    impl->scale = scale_for(parent);
    const DWORD ex_style = WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE;
    impl->window = CreateWindowExW(ex_style, kClassName, L"", WS_POPUP,
                                   0, 0, 0, 0, parent, nullptr, GetModuleHandleW(nullptr),
                                   impl.get());
    if (impl->window == nullptr)
        return nullptr;

    impl->content = CreateWindowExW(0, L"STATIC", L"", WS_CHILD | WS_VISIBLE,
                                    0, 0, 0, 0, impl->window, nullptr,
                                    GetModuleHandleW(nullptr), nullptr);
    if (impl->content == nullptr) {
        impl->dismiss(std::nullopt);
        return nullptr;
    }
    impl->place();
    impl->open = true;
    impl->install_capture();
    if (options.takes_key_focus)
        SetFocus(impl->window);

    std::weak_ptr<Impl> weak = impl;
    impl->teardown_id = scope.add_teardown([weak] {
        if (auto self = weak.lock())
            self->dismiss(std::nullopt);
    });
    return std::unique_ptr<PopupWindow>(new PopupWindow(std::move(impl)));
}

NativeViewHandle PopupWindow::content_view() const { return impl_->content; }
NativeWindowHandle PopupWindow::native_window() const { return impl_->window; }

void PopupWindow::set_size(float width, float height) {
    impl_->options.width = width;
    impl_->options.height = height;
    if (impl_->open)
        impl_->place();
}

void PopupWindow::close() { impl_->dismiss(PopupDismissReason::client); }
bool PopupWindow::is_open() const { return impl_->open; }

PopupRect PopupWindow::screen_frame() const {
    RECT rect{};
    if (impl_->window == nullptr || !GetWindowRect(impl_->window, &rect))
        return {};
    return {static_cast<float>(rect.left) / impl_->scale,
            static_cast<float>(rect.top) / impl_->scale,
            static_cast<float>(rect.right - rect.left) / impl_->scale,
            static_cast<float>(rect.bottom - rect.top) / impl_->scale};
}

float PopupWindow::backing_scale() const { return impl_->scale; }

} // namespace vellum::platform
