#pragma once

// Files and text dropped on an editor window, through OLE. The views that take
// them are found by the dispatch in drag_drop.hpp, as on the other platforms.

#include <algorithm>
#include <exception>
#include <functional>
#include <string>
#include <utility>

#include <vellum/platform/win/text_convert.hpp>
#include <vellum/platform/win32_sane.hpp>
#include <vellum/runtime/log.hpp>
#include <vellum/view/drag_drop.hpp>
#include <vellum/view/view.hpp>

#include <ole2.h>
#include <shellapi.h>

namespace vellum::view::win_drop {

/// The files in `data`, or its text when it has none.
inline DropData read_drop_data(IDataObject* data) {
    DropData out;
    if (!data) return out;
    const auto utf8 = [](const wchar_t* text, size_t length) {
        return platform::win_text::utf16_to_utf8(reinterpret_cast<const char16_t*>(text), length);
    };
    FORMATETC format{CF_HDROP, nullptr, DVASPECT_CONTENT, -1, TYMED_HGLOBAL};
    STGMEDIUM medium{};
    if (data->GetData(&format, &medium) == S_OK) {
        const auto drop = static_cast<HDROP>(medium.hGlobal);
        const UINT count = DragQueryFileW(drop, 0xFFFFFFFF, nullptr, 0);
        for (UINT i = 0; i < count; ++i) {
            std::wstring path(DragQueryFileW(drop, i, nullptr, 0) + 1, L'\0');
            const UINT length = DragQueryFileW(drop, i, path.data(), static_cast<UINT>(path.size()));
            if (length) out.file_paths.push_back(utf8(path.data(), length));
        }
        ReleaseStgMedium(&medium);
        if (!out.file_paths.empty()) {
            out.type = DropData::Type::files;
            return out;
        }
    }
    format.cfFormat = CF_UNICODETEXT;
    medium = {};
    if (data->GetData(&format, &medium) == S_OK) {
        if (const auto* text = static_cast<const wchar_t*>(GlobalLock(medium.hGlobal))) {
            // A source may leave out the terminator.
            const wchar_t* end = text + GlobalSize(medium.hGlobal) / sizeof(wchar_t);
            out.type = DropData::Type::text;
            out.text = utf8(text, static_cast<size_t>(std::find(text, end, L'\0') - text));
            GlobalUnlock(medium.hGlobal);
        }
        ReleaseStgMedium(&medium);
    }
    return out;
}

class EditorDropTarget final : public IDropTarget {
public:
    /// `to_root` takes a position in the window's physical pixels. `changed`
    /// runs after views have reacted, unless the target was closed meanwhile.
    EditorDropTarget(View& root, HWND window, std::function<Point(int, int)> to_root,
                     std::function<void()> changed)
        : root_(&root), window_(window), to_root_(std::move(to_root)),
          changed_(std::move(changed)) {}

    /// The editor is going away. OLE may keep its reference for longer.
    void close() { root_ = nullptr; }

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID id, void** out) override {
        if (!out) return E_POINTER;
        *out = id == IID_IUnknown || id == IID_IDropTarget ? static_cast<IDropTarget*>(this)
                                                           : nullptr;
        if (!*out) return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }
    // Used on the window's thread alone, as OLE requires of a drop target.
    ULONG STDMETHODCALLTYPE AddRef() override { return ++references_; }
    ULONG STDMETHODCALLTYPE Release() override {
        const ULONG left = --references_;
        if (!left) delete this;
        return left;
    }

    HRESULT STDMETHODCALLTYPE DragEnter(IDataObject* data, DWORD, POINTL point,
                                        DWORD* effect) override {
        return handle(effect, [&] {
            dragged_ = read_drop_data(data);
            return hover(point, effect);
        });
    }
    HRESULT STDMETHODCALLTYPE DragOver(DWORD, POINTL point, DWORD* effect) override {
        return handle(effect, [&] { return hover(point, effect); });
    }
    HRESULT STDMETHODCALLTYPE DragLeave() override {
        return handle(nullptr, [&] {
            leave();
            return false;
        });
    }
    HRESULT STDMETHODCALLTYPE Drop(IDataObject* data, DWORD, POINTL point,
                                   DWORD* effect) override {
        return handle(effect, [&] {
            const DropData dropped = read_drop_data(data);
            if (!can_copy(effect) || is_empty(dropped)) {
                leave();
                return false;
            }
            dragged_ = {};
            return dispatch_drop(*root_, session_, dropped, position(point));
        });
    }

private:
    ~EditorDropTarget() = default;

    static bool is_empty(const DropData& data) {
        return data.file_paths.empty() && data.text.empty();
    }
    // The source says what it allows. The views only ever copy.
    static bool can_copy(const DWORD* effect) { return effect && (*effect & DROPEFFECT_COPY); }

    Point position(POINTL screen) const {
        POINT point{screen.x, screen.y};
        ScreenToClient(window_, &point);
        return to_root_(point.x, point.y);
    }
    bool hover(POINTL point, const DWORD* effect) {
        return can_copy(effect) && !is_empty(dragged_) &&
               dispatch_drag_enter(*root_, session_, dragged_, position(point));
    }
    void leave() {
        dispatch_drag_exit(*root_, session_);
        dragged_ = {};
    }

    // A view may close the editor, which drops every other reference, and an
    // exception must not reach OLE.
    template <typename Handler>
    HRESULT handle(DWORD* effect, Handler&& handler) {
        AddRef();
        bool accepted = false;
        try {
            if (root_) accepted = handler();
            if (root_ && changed_) changed_();
        } catch (const std::exception& error) {
            runtime::log_warn("editor drop handler failed: {}", error.what());
        } catch (...) {
            runtime::log_warn("editor drop handler failed: unknown exception");
        }
        if (effect) *effect = accepted ? DROPEFFECT_COPY : DROPEFFECT_NONE;
        Release();
        return S_OK;
    }

    View* root_;
    HWND window_;
    std::function<Point(int, int)> to_root_;
    std::function<void()> changed_;
    DragSession session_;
    DropData dragged_;
    ULONG references_ = 1;
};

/// Keeps a window registered for drops. Close it before the window is destroyed.
class DropRegistration {
public:
    DropRegistration() = default;
    DropRegistration(const DropRegistration&) = delete;
    DropRegistration& operator=(const DropRegistration&) = delete;
    ~DropRegistration() { close(); }

    void open(View& root, HWND window, std::function<Point(int, int)> to_root,
              std::function<void()> changed) {
        if (target_) return;
        // Counted for each thread. It fails on a thread that the program has
        // given to another COM model, where Windows has no drag and drop.
        if (FAILED(OleInitialize(nullptr))) {
            runtime::log_warn("editor drops are off: the window's thread is not an STA");
            return;
        }
        target_ = new EditorDropTarget(root, window, std::move(to_root), std::move(changed));
        window_ = window;
        const HRESULT result = RegisterDragDrop(window, target_);
        if (FAILED(result)) {
            runtime::log_warn("editor drops are off: RegisterDragDrop failed ({:#x})",
                              static_cast<unsigned>(result));
            close();
        }
    }

    void close() {
        EditorDropTarget* target = std::exchange(target_, nullptr);
        if (!target) return;
        target->close();
        RevokeDragDrop(window_);
        target->Release();
        OleUninitialize();
    }

private:
    EditorDropTarget* target_ = nullptr;
    HWND window_ = nullptr;
};

}  // namespace vellum::view::win_drop
