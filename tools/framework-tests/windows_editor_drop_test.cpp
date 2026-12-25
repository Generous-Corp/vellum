// Files and text dropped on a Windows editor window. Real OLE drags, with the
// pointer on the window, unless a case is about one call of the protocol.

#include "framework_test.hpp"
#include "windows_test_window.hpp"

#include "../../framework/core/view/platform/win/editor_drop_target.hpp"
#include "../../framework/core/view/platform/win/win_file_drag.hpp"

#include <vellum/view/plugin_view_host.hpp>

#include <atomic>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

using namespace vellum::view;

namespace {

struct Slot : View, DropReceiver {
    bool wants = true;
    int entered = 0, left = 0;
    std::vector<DropData> dropped;
    Point at;
    std::function<void()> on_accept;

    bool accept_drag(const DropData&, Point) override {
        ++entered;
        return wants;
    }
    void leave_drag() override { ++left; }
    bool accept_drop(const DropData& data, Point local) override {
        if (!wants) return false;
        dropped.push_back(data);
        at = local;
        if (const auto run = on_accept) run();
        return true;
    }
};

struct Editor {
    HWND parent = nullptr;
    View root;
    Slot* slot = nullptr;
    std::unique_ptr<PluginViewHost> host;
    float scale;

    explicit Editor(float with_scale = 1.0f) : scale(with_scale) {
        parent = CreateWindowExW(WS_EX_TOPMOST, L"STATIC", L"editor parent",
                                 WS_POPUP | WS_VISIBLE | SS_NOTIFY, 40, 40, 900, 700, nullptr,
                                 nullptr, GetModuleHandleW(nullptr), nullptr);
        root.set_bounds({0, 0, 400, 300});
        auto child = std::make_unique<Slot>();
        slot = child.get();
        slot->set_bounds({100, 100, 100, 50});
        root.add_child(std::move(child));
        PluginViewHost::Options options;
        options.size = {400, 300};
        host = PluginViewHost::create(root, options);
        host->set_scale_factor(scale);
        host->attach_to_parent(parent);
    }
    ~Editor() {
        host.reset();
        if (IsWindow(parent)) DestroyWindow(parent);
    }
    HWND window() const { return static_cast<HWND>(host->native_handle()); }
    POINT on_screen(int x, int y) const {
        POINT point{static_cast<LONG>(x * scale), static_cast<LONG>(y * scale)};
        ClientToScreen(window(), &point);
        return point;
    }
};

constexpr ULONGLONG drag_limit_ms = 10'000;

// Lets the drag run over the window for a few steps, then drops. Cancels a drag
// that takes too long.
class ShortDrag final : public win_drag::PulpWinDropSource {
public:
    HRESULT STDMETHODCALLTYPE QueryContinueDrag(BOOL, DWORD) override {
        if (GetTickCount64() - start_ > drag_limit_ms) return DRAGDROP_S_CANCEL;
        return ++steps_ > 4 ? DRAGDROP_S_DROP : S_OK;
    }

private:
    const ULONGLONG start_ = GetTickCount64();
    int steps_ = 0;
};

// Gives the editor's registered target the calls that Windows makes during a
// drag with the pointer at `point`. For a desktop where Windows would give them
// to another window.
DWORD drag_without_windows(const Editor& e, IDataObject* data, int x, int y, DWORD allowed) {
    const POINT point = e.on_screen(x, y);
    // Where OLE keeps the target that RegisterDragDrop was given.
    auto* target = static_cast<IDropTarget*>(GetPropW(e.window(), L"OleDropTargetInterface"));
    CHECK(target != nullptr);
    if (!target) return DROPEFFECT_NONE;
    target->AddRef();
    const POINTL at{point.x, point.y};
    DWORD effect = allowed;
    CHECK(target->DragEnter(data, MK_LBUTTON, at, &effect) == S_OK);
    effect = allowed;
    CHECK(target->DragOver(MK_LBUTTON, at, &effect) == S_OK);
    if (effect & allowed) {
        effect = allowed;
        CHECK(target->Drop(data, 0, at, &effect) == S_OK);
    } else {
        CHECK(target->DragLeave() == S_OK);
        effect = DROPEFFECT_NONE;
    }
    target->Release();
    return effect;
}

// Drags `data` to a logical position and drops it. Returns what the target did.
DWORD drag(const Editor& e, IDataObject* data, int x, int y, DWORD allowed) {
    const POINT point = e.on_screen(x, y);
    if (framework_test::window_in_front(e.window(), point)) {
        std::printf("  not checked: the drag through Windows, another window would get it\n");
        return drag_without_windows(e, data, x, y, allowed);
    }
    SetCursorPos(point.x, point.y);
    // The drag loop only looks again when the mouse moves. If it never does,
    // nothing ends the drag, so the test ends itself.
    std::atomic<bool> done{false};
    std::thread mover([&] {
        const ULONGLONG start = GetTickCount64();
        for (int i = 0; !done; ++i) {
            if (GetTickCount64() - start > drag_limit_ms + 5'000) {
                framework_test::window_in_front(e.window(), point);
                std::printf("FAIL the drag did not end\n");
                std::fflush(stdout);
                std::_Exit(1);
            }
            mouse_event(MOUSEEVENTF_MOVE, i % 2 ? 1 : static_cast<DWORD>(-1), 0, 0, 0);
            Sleep(10);
        }
    });
    auto* source = new ShortDrag();
    DWORD effect = DROPEFFECT_NONE;
    const HRESULT result = DoDragDrop(data, source, allowed, &effect);
    done = true;
    mover.join();
    source->Release();
    std::printf("drag result %#lx effect %lu\n", static_cast<unsigned long>(result),
                static_cast<unsigned long>(effect));
    CHECK(result != DRAGDROP_S_CANCEL);
    return effect;
}

IDataObject* files(const std::vector<std::string>& paths) {
    return new win_drag::PulpWinFileDataObject(win_drag::make_hdrop_global(paths));
}

using Drag = DWORD (*)(const Editor&, IDataObject*, int, int, DWORD);

void check_drops_at_every_scale(Drag drag) {
    OleInitialize(nullptr);
    for (const float scale : {1.0f, 1.5f}) {
        Editor e(scale);
        IDataObject* data = files({"C:\\samples\\kick.wav", "C:\\samples\\gro\xC3\x9F.wav"});
        CHECK(drag(e, data, 120, 110, DROPEFFECT_COPY | DROPEFFECT_LINK) == DROPEFFECT_COPY);
        CHECK(e.slot->entered > 0);
        CHECK(e.slot->dropped.size() == 1);
        if (e.slot->dropped.size() == 1) {
            const DropData& got = e.slot->dropped[0];
            CHECK(got.type == DropData::Type::files);
            CHECK((got.file_paths == std::vector<std::string>{"C:\\samples\\kick.wav",
                                                              "C:\\samples\\gro\xC3\x9F.wav"}));
            CHECK(std::abs(e.slot->at.x - 20) <= 2 && std::abs(e.slot->at.y - 10) <= 2);
        }
        // Outside the view nothing takes it, and the source is told so.
        CHECK(drag(e, data, 20, 250, DROPEFFECT_COPY) == DROPEFFECT_NONE);
        CHECK(e.slot->dropped.size() == 1);
        // A source that will only move its files must not be told of a copy.
        CHECK(drag(e, data, 120, 110, DROPEFFECT_MOVE) == DROPEFFECT_NONE);
        CHECK(e.slot->dropped.size() == 1);
        data->Release();
    }
    OleUninitialize();
}

FRAMEWORK_TEST(dropped_files_reach_the_view_under_the_pointer) {
    check_drops_at_every_scale(drag);
}

FRAMEWORK_TEST(the_registered_target_finds_the_view_at_a_point_of_the_screen) {
    check_drops_at_every_scale(drag_without_windows);
}

FRAMEWORK_TEST(a_window_takes_drops_only_while_attached) {
    OleInitialize(nullptr);
    Editor e;
    HWND window = e.window();
    CHECK(RevokeDragDrop(window) == S_OK);
    e.host->detach();
    CHECK(RevokeDragDrop(window) == DRAGDROP_E_NOTREGISTERED);
    e.host->attach_to_parent(e.parent);
    e.host->attach_to_parent(e.parent);
    CHECK(RevokeDragDrop(window) == S_OK);
    OleUninitialize();
}

FRAMEWORK_TEST(a_drop_may_close_the_editor) {
    OleInitialize(nullptr);
    Editor e;
    e.slot->on_accept = [&] { e.host.reset(); };
    IDataObject* data = files({"C:\\preset.json"});
    CHECK(drag(e, data, 120, 110, DROPEFFECT_COPY) == DROPEFFECT_COPY);
    CHECK(e.host == nullptr);
    data->Release();
    OleUninitialize();
}

FRAMEWORK_TEST(the_window_may_be_destroyed_from_outside) {
    OleInitialize(nullptr);
    Editor e;
    DestroyWindow(e.parent);
    CHECK(e.host->native_handle() == nullptr);
    OleUninitialize();
}

// Text as a source without a terminator hands it over.
class TextData final : public win_drag::PulpWinFileDataObject {
public:
    TextData() : PulpWinFileDataObject(nullptr) {}
    HRESULT STDMETHODCALLTYPE GetData(FORMATETC* format, STGMEDIUM* medium) override {
        if (format->cfFormat != CF_UNICODETEXT) return DV_E_FORMATETC;
        const std::wstring text(4096 / sizeof(wchar_t), L'\x00E9');
        medium->tymed = TYMED_HGLOBAL;
        medium->pUnkForRelease = nullptr;
        medium->hGlobal = GlobalAlloc(GMEM_MOVEABLE, 4096);
        std::memcpy(GlobalLock(medium->hGlobal), text.data(), 4096);
        GlobalUnlock(medium->hGlobal);
        return S_OK;
    }
};

FRAMEWORK_TEST(text_ends_with_its_memory) {
    auto* data = new TextData();
    const DropData got = win_drop::read_drop_data(data);
    CHECK(got.type == DropData::Type::text);
    // Two UTF-8 bytes for each letter, and Windows may round the memory up.
    CHECK(got.text.size() >= 4096 && got.text.size() < 4096 + 256);
    data->Release();
}

FRAMEWORK_TEST(a_view_that_throws_refuses_the_drop) {
    Editor e;
    int changes = 0;
    auto* target = new win_drop::EditorDropTarget(
        e.root, e.window(), [](int, int) { return Point{120, 110}; }, [&] { ++changes; });
    IDataObject* data = files({"C:\\a.wav"});
    DWORD effect = DROPEFFECT_COPY;
    CHECK(target->DragEnter(data, 0, {0, 0}, &effect) == S_OK);
    CHECK(effect == DROPEFFECT_COPY && changes == 1);
    CHECK(target->DragLeave() == S_OK);
    CHECK(e.slot->left == 1);
    e.slot->on_accept = [] { throw std::runtime_error("no"); };
    effect = DROPEFFECT_COPY;
    CHECK(target->Drop(data, 0, {0, 0}, &effect) == S_OK);
    CHECK(effect == DROPEFFECT_NONE);
    target->close();
    effect = DROPEFFECT_COPY;
    CHECK(target->DragEnter(data, 0, {0, 0}, &effect) == S_OK);
    CHECK(effect == DROPEFFECT_NONE);
    target->Release();
    data->Release();
}

}  // namespace

int main() { return framework_test::run_all(); }
