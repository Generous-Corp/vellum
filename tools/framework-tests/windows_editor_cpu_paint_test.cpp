// What a Windows editor window shows without a GPU: one that asked for none, one
// whose GPU fails to start, and one that loses it later. Also what it shows
// before it may present, and that a click hits what is seen at that pixel at
// every display scale. The colours are read back from the picture that Windows
// makes of the window, and from the screen too unless another window covers it,
// because drawing that the window accepts can still stay invisible.

#include "windows_test_window.hpp"

#include <vellum/canvas/canvas.hpp>
#include <vellum/platform/win32_sane.hpp>
#include <vellum/render/gpu_surface.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include "webgpu/webgpu_cpp.h"

#include <psapi.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <functional>
#include <iterator>
#include <memory>
#include <string_view>
#include <utility>
#include <vector>

using namespace vellum::view;
using framework_test::window_under;
using framework_test::WindowPicture;
using State = PluginViewHost::GpuSurfaceState;

namespace {

bool run_until(const std::function<bool()>& done, double seconds) {
    const auto start = std::chrono::steady_clock::now();
    while (!done()) {
        if (std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count() >
            seconds)
            return false;
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 5, QS_ALLINPUT);
    }
    return true;
}

struct Environment {
    Environment(const char* name, const char* value) : name_(name) {
        SetEnvironmentVariableA(name, value);
    }
    ~Environment() { SetEnvironmentVariableA(name_, nullptr); }
    const char* name_;
};
constexpr const char* allow_software = "VELLUM_WINDOWS_ALLOW_SOFTWARE_GPU";
constexpr const char* init_fails = "VELLUM_TEST_PLUGIN_GPU_INIT_FAILS";
constexpr const char* frames_fail = "VELLUM_TEST_PLUGIN_GPU_FRAMES_FAIL";

// One colour, with a second one over the right half.
struct Scene : View {
    uint32_t left = 0xC02040;
    uint32_t right = 0x20A060;
    std::function<void()> next_paint;  // runs once, before anything is drawn
    std::function<void()> next_resize;
    int paints = 0;
    void on_resized() override {
        if (const auto call = std::exchange(next_resize, nullptr)) call();
    }
    void paint(vellum::canvas::Canvas& canvas) override {
        ++paints;
        if (const auto call = std::exchange(next_paint, nullptr)) call();
        canvas.set_fill_color(vellum::canvas::Color::hex(left));
        canvas.fill_rect(0, 0, 200, 300);
        canvas.set_fill_color(vellum::canvas::Color::hex(right));
        canvas.fill_rect(200, 0, 200, 300);
    }
};

HWND make_parent() {
    // Without SS_NOTIFY, WindowFromPoint looks through it.
    HWND parent = CreateWindowExW(WS_EX_TOPMOST, L"STATIC", L"editor parent",
                                  WS_POPUP | WS_VISIBLE | SS_NOTIFY, 40, 40, 900, 700, nullptr,
                                  nullptr, GetModuleHandleW(nullptr), nullptr);
    UpdateWindow(parent);
    return parent;
}

struct Editor {
    HWND parent = make_parent();
    Scene root;
    std::unique_ptr<PluginViewHost> host;
    float scale;

    explicit Editor(bool use_gpu, float with_scale = 1.0f, bool needs_gpu = false,
                    PluginViewHost::Options options = {})
        : scale(with_scale) {
        root.set_bounds({0, 0, 400, 300});
        root.set_requires_gpu_host(needs_gpu);
        options.size = {400, 300};
        options.use_gpu = use_gpu;
        host = PluginViewHost::create(root, options);
        if (scale > 0) host->set_scale_factor(scale);  // else it follows Windows
    }
    ~Editor() {
        host.reset();
        DestroyWindow(parent);
    }
    HWND window() const { return static_cast<HWND>(host->native_handle()); }
    HWND cover() const { return GetWindow(window(), GW_CHILD); }

    POINT on_screen(int x, int y) const {
        POINT point{static_cast<LONG>(x * scale), static_cast<LONG>(y * scale)};
        ClientToScreen(window(), &point);
        return point;
    }
    bool shows_scene() const { return shows(root.left, root.right); }
    bool shows(uint32_t left, uint32_t right) const {
        const bool shown = run_until([&] {
            const WindowPicture picture(window());
            return picture.at(on_screen(10, 200)).is(left) &&
                   picture.at(on_screen(390, 290)).is(right) &&
                   picture.at(on_screen(190, 200)).is(left) &&
                   picture.at(on_screen(210, 200)).is(right);
        }, 5);
        if (!shown) {
            const WindowPicture picture(window());
            framework_test::print("left", picture.at(on_screen(10, 200)));
            framework_test::print("right", picture.at(on_screen(390, 290)));
            std::printf("  expected %06x %06x\n", static_cast<unsigned>(left),
                        static_cast<unsigned>(right));
        }
        return shown;
    }
    void recolour(uint32_t left, uint32_t right) {
        root.left = left;
        root.right = right;
        root.request_repaint();
    }
};

// Whether a GPU editor starts at all here, on a software adapter included. The
// log above the skip says why it did not.
bool has_gpu(const Editor& e) {
    if (e.host->is_gpu_backed()) {
        std::printf("  paints on the GPU\n");
        return true;
    }
    framework_test::skip_case("the GPU did not start, not even a software one");
    return false;
}

FRAMEWORK_TEST(an_editor_that_wants_no_gpu_is_painted) {
    for (const float scale : {1.0f, 1.5f}) {
        Editor e(false, scale);
        CHECK(e.host->gpu_surface_state() == State::unavailable);
        CHECK(!e.host->capture_back_buffer_png().empty());
        e.host->attach_to_parent(e.parent);
        CHECK(e.shows_scene());
        CHECK(!e.host->is_gpu_backed());
        CHECK(e.cover() == nullptr);
        e.recolour(0x102030, 0xE0D0C0);
        CHECK(e.shows_scene());
        e.host->set_size(400, 320);
        CHECK(e.shows_scene());
    }
}

// A coloured control that counts the presses it gets.
struct Mark : View {
    static constexpr uint32_t colour = 0xF0E020;
    int presses = 0;
    void on_mouse_event(const MouseEvent& event) override {
        if (event.phase == MousePhase::press) ++presses;
    }
    void paint(vellum::canvas::Canvas& canvas) override {
        canvas.set_fill_color(vellum::canvas::Color::hex(colour));
        canvas.fill_rect(0, 0, bounds().width, bounds().height);
    }
};

// A mark at (340, 240) to (380, 280), near the far corner of the editor.
struct MarkedEditor : Editor {
    Mark* mark = nullptr;

    MarkedEditor(bool use_gpu, float with_scale) : Editor(use_gpu, with_scale) {
        auto child = std::make_unique<Mark>();
        mark = child.get();
        mark->set_position(View::Position::absolute);
        mark->set_left(340);
        mark->set_top(240);
        mark->flex().preferred_width = 40;
        mark->flex().preferred_height = 40;
        mark->set_bounds({340, 240, 40, 40});
        root.add_child(std::move(child));
        host->attach_to_parent(parent);
    }

    // Presses the window that a click at a physical pixel of the editor reaches.
    // Returns whether the mark got the press.
    bool press_reaches_mark(int x, int y) const {
        POINT point{x, y};
        ClientToScreen(window(), &point);
        const HWND target = window_under(window(), point);
        if (target != window()) return false;
        ScreenToClient(target, &point);
        const int before = mark->presses;
        const LPARAM at = MAKELPARAM(point.x, point.y);
        SendMessageW(target, WM_LBUTTONDOWN, MK_LBUTTON, at);
        SendMessageW(target, WM_LBUTTONUP, 0, at);
        return mark->presses == before + 1;
    }
    WindowPicture::Seen seen(int x, int y) const {
        POINT point{x, y};
        ClientToScreen(window(), &point);
        return WindowPicture(window()).at(point);
    }
    bool shows_mark(int x, int y) const { return seen(x, y).is(Mark::colour); }
    bool shows_no_mark(int x, int y) const { return seen(x, y).is_not(Mark::colour); }

    // The mark's first and last physical pixels show it and take the press.
    // Their neighbours outside do neither.
    void check_mark(uint32_t width, uint32_t height) const {
        const float s = host->scale_factor();
        std::printf("  %ux%u at %.0f%%\n", width, height, s * 100);
        RECT client{};
        GetClientRect(window(), &client);
        CHECK(client.right == std::lround(width * s));
        CHECK(client.bottom == std::lround(height * s));
        CHECK(host->get_size().width == width);
        CHECK(host->get_size().height == height);

        const auto pixel = [s](int logical) { return static_cast<int>(std::lround(logical * s)); };
        const int left = pixel(340), top = pixel(240), right = pixel(380), bottom = pixel(280);
        const int x = (left + right) / 2, y = (top + bottom) / 2;
        CHECK(run_until([&] { return shows_mark(left, top) && shows_mark(right - 1, bottom - 1); },
                        5));
        for (const POINT in : {POINT{left, top}, POINT{right - 1, bottom - 1}}) {
            CHECK(shows_mark(in.x, in.y));
            CHECK(press_reaches_mark(in.x, in.y));
        }
        for (const POINT out :
             {POINT{left - 1, y}, POINT{x, top - 1}, POINT{right, y}, POINT{x, bottom}}) {
            CHECK(shows_no_mark(out.x, out.y));
            CHECK(!press_reaches_mark(out.x, out.y));
        }
    }

    void check_at_every_size(const std::function<void(float)>& change_scale) const {
        check_mark(400, 300);
        host->set_size(420, 310);
        check_mark(420, 310);
        // The scale changes under an open editor, and back.
        const float opened_at = host->scale_factor();
        const float other = opened_at == 2.0f ? 1.0f : 2.0f;
        for (const float next : {other, opened_at}) {
            change_scale(next);
            CHECK(host->scale_factor() == next);
            check_mark(420, 310);
        }
    }
    void check_at_every_size() const {
        check_at_every_size([this](float next) { host->set_scale_factor(next); });
    }
};

// Answers GetDpiForWindow for every module of this process, for the scales that
// the display of the test machine does not offer.
class DisplayDpi {
public:
    explicit DisplayDpi(UINT dpi) {
        answer = dpi;
        HMODULE modules[512];
        DWORD bytes = 0;
        K32EnumProcessModules(GetCurrentProcess(), modules, sizeof modules, &bytes);
        const size_t count = std::min<size_t>(bytes / sizeof(HMODULE), std::size(modules));
        for (size_t i = 0; i < count; ++i) replace_in(modules[i]);
    }
    ~DisplayDpi() {
        for (const auto& [slot, original] : replaced_) write(slot, original);
    }
    DisplayDpi(const DisplayDpi&) = delete;
    DisplayDpi& operator=(const DisplayDpi&) = delete;
    bool in_use() const { return !replaced_.empty(); }
    static inline UINT answer = 96;

private:
    static UINT WINAPI answer_dpi(HWND) { return answer; }
    static void write(ULONG_PTR* slot, ULONG_PTR value) {
        DWORD before = 0;
        if (!VirtualProtect(slot, sizeof *slot, PAGE_READWRITE, &before)) return;
        *slot = value;
        VirtualProtect(slot, sizeof *slot, before, &before);
    }
    void replace_in(HMODULE module) {
        auto* base = reinterpret_cast<std::byte*>(module);
        const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
        const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS*>(base + dos->e_lfanew);
        const auto& table = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
        if (!table.VirtualAddress) return;
        const auto* import =
            reinterpret_cast<const IMAGE_IMPORT_DESCRIPTOR*>(base + table.VirtualAddress);
        for (; import->Name; ++import) {
            if (!import->OriginalFirstThunk) continue;
            const auto* name =
                reinterpret_cast<const IMAGE_THUNK_DATA*>(base + import->OriginalFirstThunk);
            auto* slot = reinterpret_cast<IMAGE_THUNK_DATA*>(base + import->FirstThunk);
            for (; name->u1.AddressOfData; ++name, ++slot) {
                if (IMAGE_SNAP_BY_ORDINAL(name->u1.Ordinal)) continue;
                const auto* entry =
                    reinterpret_cast<const IMAGE_IMPORT_BY_NAME*>(base + name->u1.AddressOfData);
                if (std::string_view(reinterpret_cast<const char*>(entry->Name)) !=
                    "GetDpiForWindow")
                    continue;
                auto* address = reinterpret_cast<ULONG_PTR*>(&slot->u1.Function);
                replaced_.emplace_back(address, *address);
                write(address, reinterpret_cast<ULONG_PTR>(&answer_dpi));
            }
        }
    }
    std::vector<std::pair<ULONG_PTR*, ULONG_PTR>> replaced_;
};

FRAMEWORK_TEST(what_is_seen_at_a_pixel_is_what_a_click_there_hits) {
    for (const float scale : {1.0f, 1.5f, 2.0f}) MarkedEditor(false, scale).check_at_every_size();
}

FRAMEWORK_TEST(what_the_gpu_shows_at_a_pixel_is_what_a_click_there_hits) {
    const Environment allow(allow_software, "1");
    for (const float scale : {1.0f, 1.5f, 2.0f}) {
        MarkedEditor e(true, scale);
        if (!has_gpu(e)) return;
        e.check_at_every_size();
    }
}

FRAMEWORK_TEST(a_click_hits_what_is_seen_when_the_editor_follows_windows) {
    for (const float scale : {1.0f, 1.5f, 2.0f}) {
        const DisplayDpi display(static_cast<UINT>(scale * 96));
        CHECK(display.in_use());
        MarkedEditor e(false, 0);
        CHECK(e.host->scale_factor() == scale);
        // Windows tells a top-level window and its children in different ways.
        for (const UINT message : {UINT{WM_DPICHANGED_AFTERPARENT}, UINT{WM_DPICHANGED}}) {
            e.host->set_size(400, 300);
            e.check_at_every_size([&](float next) {
                DisplayDpi::answer = static_cast<UINT>(next * 96);
                RECT suggested{0, 0, 10, 10};
                const bool child = message == WM_DPICHANGED_AFTERPARENT;
                SendMessageW(e.window(), message,
                             child ? 0 : MAKEWPARAM(DisplayDpi::answer, DisplayDpi::answer),
                             child ? 0 : reinterpret_cast<LPARAM>(&suggested));
            });
        }
        // Opened again in a window on another display.
        e.host->detach();
        DisplayDpi::answer = scale == 2.0f ? 96 : 192;
        e.host->attach_to_parent(e.parent);
        CHECK(e.host->scale_factor() == (scale == 2.0f ? 1.0f : 2.0f));
        e.check_mark(420, 310);
    }
}

// The largest mode and a chosen scale for the main display; at the end
// its usual mode and 100%.
class RealDisplay {
public:
    RealDisplay() {
        DEVMODEW best{}, mode{};
        mode.dmSize = sizeof mode;
        for (DWORD i = 0; EnumDisplaySettingsW(nullptr, i, &mode); ++i)
            if (mode.dmBitsPerPel == 32 && mode.dmPelsWidth * mode.dmPelsHeight >
                                               best.dmPelsWidth * best.dmPelsHeight)
                best = mode;
        ChangeDisplaySettingsW(&best, 0);
    }
    ~RealDisplay() {
        set_scale(0);
        ChangeDisplaySettingsW(nullptr, 0);
    }
    RealDisplay(const RealDisplay&) = delete;
    RealDisplay& operator=(const RealDisplay&) = delete;

    // `step` counts from 100%: 125%, 150%, 175%. These are the calls of Windows'
    // own Settings; they have no documented names.
    bool set_scale(int step) const {
        UINT32 paths = 0, modes = 0;
        if (GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, &paths, &modes)) return false;
        std::vector<DISPLAYCONFIG_PATH_INFO> path(paths);
        std::vector<DISPLAYCONFIG_MODE_INFO> mode(modes);
        if (QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, &paths, path.data(), &modes, mode.data(),
                               nullptr) ||
            paths == 0)
            return false;
        struct {
            DISPLAYCONFIG_DEVICE_INFO_HEADER header;
            INT32 lowest, current, highest;  // counted from the recommended scale
        } get{};
        get.header.type = static_cast<DISPLAYCONFIG_DEVICE_INFO_TYPE>(-3);
        get.header.size = sizeof get;
        get.header.adapterId = path[0].sourceInfo.adapterId;
        get.header.id = path[0].sourceInfo.id;
        if (DisplayConfigGetDeviceInfo(&get.header) || get.lowest + step > get.highest)
            return false;
        struct {
            DISPLAYCONFIG_DEVICE_INFO_HEADER header;
            INT32 scale;
        } set{};
        set.header = get.header;
        set.header.type = static_cast<DISPLAYCONFIG_DEVICE_INFO_TYPE>(-4);
        set.header.size = sizeof set;
        set.scale = get.lowest + step;
        return DisplayConfigSetDeviceInfo(&set.header) == ERROR_SUCCESS;
    }
};

FRAMEWORK_TEST(a_click_hits_what_is_seen_on_a_display_at_150_percent) {
    if (!framework_test::on_a_hosted_runner())
        return framework_test::skip_case("it changes the scale of the display");
    const auto before = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    {
        const RealDisplay display;
        const HWND probe = make_parent();
        const bool scaled = display.set_scale(2) &&
                            run_until([&] { return GetDpiForWindow(probe) == 144; }, 10);
        DestroyWindow(probe);
        if (scaled) {
            MarkedEditor e(false, 0);
            CHECK(e.host->scale_factor() == 1.5f);
            e.check_mark(400, 300);
            // Now Windows itself tells the open editor.
            CHECK(display.set_scale(0));
            CHECK(run_until([&] { return e.host->scale_factor() == 1.0f; }, 10));
            e.check_mark(400, 300);
            CHECK(display.set_scale(2));
            CHECK(run_until([&] { return e.host->scale_factor() == 1.5f; }, 10));
            e.check_mark(400, 300);
        } else {
            framework_test::skip_case("the display does not take 150%");
        }
    }
    SetThreadDpiAwarenessContext(before);
}

// The other cases may run behind the runner's own setup window. This one shows
// on every machine what they read then.
FRAMEWORK_TEST(an_editor_behind_another_window_is_read_all_the_same) {
    const Environment allow(allow_software, "1");
    for (const bool use_gpu : {false, true}) {
        MarkedEditor e(use_gpu, 1.5f);
        if (use_gpu && !has_gpu(e)) return;
        CHECK(e.shows_scene());
        HWND& cover = framework_test::cover_of_the_test();
        cover = make_parent();
        CHECK(!e.seen(10, 10).screen);
        e.recolour(0x3050F0, 0x102030);
        CHECK(e.shows_scene());
        e.check_mark(400, 300);
        CHECK(!e.seen(10, 10).is(0x102030));
        DestroyWindow(cover);
        cover = nullptr;
        CHECK(e.shows_scene());
    }
}

FRAMEWORK_TEST(an_uncovered_editor_is_painted_whole) {
    Editor e(false);
    e.host->attach_to_parent(e.parent);
    CHECK(e.shows_scene());
    HWND other = CreateWindowExW(WS_EX_TOPMOST, L"STATIC", L"", WS_POPUP | WS_VISIBLE, 40, 40, 150,
                                 700, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    UpdateWindow(other);
    // Changes under the other window and beside it, then shows both at once.
    e.root.left = 0x3050F0;
    e.root.right = 0xF0E020;
    DestroyWindow(other);
    RedrawWindow(e.window(), nullptr, nullptr, RDW_INVALIDATE);
    CHECK(e.shows_scene());
}

FRAMEWORK_TEST(a_gpu_that_does_not_start_leaves_a_painted_editor) {
    for (const char* stage : {"1", "after-surface"}) {
        const Environment fail(init_fails, stage);
        Editor e(true, 1.5f, /*needs_gpu=*/true);
        CHECK(e.host->gpu_surface_state() == State::pending);
        CHECK(e.root.child_count() == 0);
        e.host->attach_to_parent(e.parent);
        CHECK(e.host->gpu_surface_state() == State::unavailable);
        CHECK(!e.host->is_gpu_backed());
        CHECK(e.root.child_count() == 1);  // the notice
        CHECK(e.shows_scene());
        e.host.reset();
        CHECK(e.root.child_count() == 0);
    }
}

FRAMEWORK_TEST(nobody_waits_for_a_surface_once_attached) {
    Editor e(true);
    e.host->attach_to_parent(e.parent);
    std::printf("gpu backed: %d\n", e.host->is_gpu_backed());
    CHECK(e.host->gpu_surface_state() != State::pending);
    CHECK((e.host->gpu_surface_state() == State::ready) == e.host->is_gpu_backed());
    CHECK(e.shows_scene());
}

FRAMEWORK_TEST(an_editor_that_needs_the_gpu_takes_a_software_one) {
    bool available = false;
    {
        const Environment allow(allow_software, "1");
        Editor e(true);
        e.host->attach_to_parent(e.parent);
        available = has_gpu(e);
    }
    if (!available) return;
    Editor e(true, 1.0f, /*needs_gpu=*/true);
    e.host->attach_to_parent(e.parent);
    CHECK(e.host->is_gpu_backed());
    CHECK(e.root.child_count() == 0);
    CHECK(e.shows_scene());
}

FRAMEWORK_TEST(an_editor_that_loses_its_gpu_is_painted_and_gets_it_back) {
    const Environment allow(allow_software, "1");
    Editor e(true, 1.5f, /*needs_gpu=*/true);
    std::vector<State> states;
    const auto subscription = e.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) { states.push_back(status.state); });
    e.host->attach_to_parent(e.parent);
    if (!has_gpu(e)) return;
    CHECK(e.shows_scene());
    {
        const Environment fail(frames_fail, "1");
        e.recolour(0x3050F0, 0xF0E020);
        CHECK(run_until([&] { return !e.host->is_gpu_backed(); }, 10));
        CHECK(e.host->gpu_surface_state() == State::unavailable);
        CHECK(e.root.child_count() == 1);
        CHECK(e.shows_scene());
        e.recolour(0x102030, 0xE0D0C0);
        CHECK(e.shows_scene());
        // The window over the old GPU one leaves the pointer to the editor.
        CHECK(e.cover() != nullptr);
        CHECK(window_under(e.window(), e.on_screen(100, 200)) == e.window());
    }
    e.host->detach();
    CHECK(e.host->gpu_surface_state() == State::pending);
    e.host->attach_to_parent(e.parent);
    CHECK(e.host->is_gpu_backed());
    CHECK(e.cover() == nullptr);
    CHECK(e.root.child_count() == 0);
    e.recolour(0x208040, 0x8040C0);
    CHECK(e.shows_scene());
    CHECK((states == std::vector<State>{State::pending, State::ready, State::unavailable,
                                        State::pending, State::ready}));
}

// A caller that defers the first frame gets the background and no view, while
// scripts already run.
FRAMEWORK_TEST(a_deferred_editor_shows_its_background_until_it_may_present) {
    const Environment allow(allow_software, "1");
    constexpr uint32_t background = 0x405060;
    for (const bool use_gpu : {false, true}) {
        PluginViewHost::Options options;
        options.defer_presentation = true;
        options.background_rgb = background;
        Editor e(use_gpu, 1.0f, false, options);
        int polls = 0;
        e.host->set_idle_callback([&] { ++polls; });
        e.host->attach_to_parent(e.parent);
        if (use_gpu && !has_gpu(e)) return;
        CHECK(e.host->present_first_frame());
        CHECK(e.shows(background, background));
        // A view that changes does not end the wait either.
        e.recolour(0x3050F0, 0xF0E020);
        const int before = polls;
        CHECK(run_until([&] { return polls > before + 5; }, 5));
        CHECK(e.shows(background, background));
        CHECK(e.root.paints == 0);
        e.host->resume_presentation();
        CHECK(e.shows_scene());
        CHECK(e.root.paints > 0);
    }
}

// A program may keep many editors open and show one. A hidden one gives back the
// GPU memory it keeps between frames, and paints the same when it is shown.
FRAMEWORK_TEST(a_hidden_editor_gives_back_its_gpu_memory) {
    const Environment allow(allow_software, "1");
    Editor e(true);
    // A blur draws in a target of its own, which is kept for the next frame.
    auto blurred = std::make_unique<View>();
    blurred->set_bounds({100, 20, 200, 100});
    blurred->set_background_color(vellum::canvas::Color::hex(0xF0E020));
    blurred->set_filter_blur(6);
    e.root.add_child(std::move(blurred));
    e.host->attach_to_parent(e.parent);
    if (!has_gpu(e)) return;
    CHECK(e.shows_scene());
    const auto print = [](const char* when, const PluginViewHost::GpuCacheUsage& usage) {
        std::printf("  %s: %zu bytes, %zu of them can be freed\n", when, usage.budgeted,
                    usage.purgeable);
    };
    const auto picture = e.host->capture_back_buffer_png();
    CHECK(!picture.empty());
    const auto shown = e.host->gpu_cache_usage();
    print("shown", shown);
    CHECK(shown.purgeable > 0);
    ShowWindow(e.parent, SW_HIDE);
    const auto freed = [&] {
        const auto usage = e.host->gpu_cache_usage();
        return usage.purgeable == 0 && usage.budgeted < shown.budgeted;
    };
    CHECK(run_until(freed, 5));
    const auto hidden = e.host->gpu_cache_usage();
    print("hidden", hidden);
    // A picture taken while hidden fills the memory again, but not for long.
    CHECK(e.host->capture_back_buffer_png() == picture);
    print("captured", e.host->gpu_cache_usage());
    CHECK(run_until(freed, 5));
    ShowWindow(e.parent, SW_SHOWNOACTIVATE);
    // The first frame is already right.
    CHECK(e.host->capture_back_buffer_png() == picture);
    CHECK(e.shows_scene());
    print("shown again", e.host->gpu_cache_usage());
    // CLAP tells the plug-in that it is hidden and may leave the window as it
    // is. The call right after a frame has to free that frame's memory too.
    run_until([] { return false; }, 0.2);
    CHECK(e.host->present_first_frame());
    e.host->release_gpu_caches();
    print("released", e.host->gpu_cache_usage());
    // The frame's own memory cannot be freed until the GPU has finished it.
    const bool all_freed = run_until(
        [&] { return freed() && e.host->gpu_cache_usage().budgeted <= hidden.budgeted; }, 5);
    print("later", e.host->gpu_cache_usage());
    CHECK(all_freed);
    CHECK(IsWindowVisible(e.window()));
    e.root.left = 0x3050F0;
    const auto changed = e.host->capture_back_buffer_png();
    CHECK(!changed.empty() && changed != picture);
    CHECK(e.shows_scene());
    e.root.left = 0xC02040;
    // Without a parent there is no GPU surface, and so no memory.
    e.host->detach();
    CHECK(e.host->gpu_cache_usage().budgeted == 0);
    e.host->attach_to_parent(e.parent);
    CHECK(e.host->capture_back_buffer_png() == picture);
    CHECK(e.shows_scene());
}

// As after a driver reset or update.
void lose_gpu(PluginViewHost& host) {
    auto* gpu = host.gpu_surface();
    CHECK(gpu != nullptr);
    if (gpu)
        static_cast<wgpu::Device*>(gpu->dawn_device_handle())
            ->ForceLoss(wgpu::DeviceLostReason::Unknown, "a test lost it");
}

FRAMEWORK_TEST(a_lost_gpu_is_replaced_while_nothing_new_is_shown) {
    const Environment allow(allow_software, "1");
    Editor e(true);
    std::vector<State> states;
    const auto subscription = e.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) { states.push_back(status.state); });
    e.host->attach_to_parent(e.parent);
    if (!has_gpu(e)) return;
    CHECK(e.shows_scene());
    states.clear();
    lose_gpu(*e.host);
    CHECK(run_until([&] { return states.size() >= 2; }, 10));
    CHECK((states == std::vector<State>{State::pending, State::ready}));
    CHECK(e.host->is_gpu_backed());
    CHECK(e.shows_scene());
    e.recolour(0x3050F0, 0xF0E020);
    CHECK(e.shows_scene());
    CHECK(!e.host->capture_back_buffer_png().empty());
}

FRAMEWORK_TEST(a_gpu_that_is_lost_again_and_again_is_given_up) {
    const Environment allow(allow_software, "1");
    Editor e(true);
    e.host->attach_to_parent(e.parent);
    if (!has_gpu(e)) return;
    int made = 0;
    const auto subscription =
        e.host->observe_gpu_surface([&](const PluginViewHost::GpuSurfaceStatus& status) {
            made += status.state == State::ready;
        });
    made = 0;
    CHECK(run_until([&] {
        if (e.host->is_gpu_backed()) lose_gpu(*e.host);
        return e.host->gpu_surface_state() == State::unavailable;
    }, 20));
    CHECK(made == 3);
    CHECK(e.shows_scene());
    e.recolour(0x3050F0, 0xF0E020);
    CHECK(e.shows_scene());
    // Another parent starts over.
    HWND second = make_parent();
    e.host->attach_to_parent(second);
    CHECK(e.host->is_gpu_backed());
    CHECK(e.shows_scene());
    e.host->detach();
    DestroyWindow(second);
}

FRAMEWORK_TEST(another_parent_gets_a_new_gpu_surface) {
    const Environment allow(allow_software, "1");
    Editor e(true);
    int made = 0;
    const auto subscription = e.host->observe_gpu_surface(
        [&](const PluginViewHost::GpuSurfaceStatus& status) { made += status.state == State::ready; });
    e.host->attach_to_parent(e.parent);
    if (!has_gpu(e)) return;
    CHECK(e.shows_scene());
    e.host->attach_to_parent(e.parent);
    CHECK(made == 1);
    HWND second = make_parent();
    e.host->attach_to_parent(second);
    CHECK(made == 2);
    e.recolour(0x3050F0, 0xF0E020);
    CHECK(e.shows_scene());
    e.host->detach();
    DestroyWindow(second);
}

// The other parent may be on a monitor with a better adapter.
FRAMEWORK_TEST(an_editor_on_a_software_adapter_tries_the_gpu_under_another_parent) {
    {
        const Environment allow(allow_software, "1");
        Editor probe(true);
        probe.host->attach_to_parent(probe.parent);
        if (!has_gpu(probe)) return;
    }
    Editor e(true);
    e.host->attach_to_parent(e.parent);
    if (e.host->is_gpu_backed()) {
        framework_test::skip_case("this machine has a hardware GPU");
        return;
    }
    CHECK(e.shows_scene());
    e.host->attach_to_parent(e.parent);
    CHECK(e.host->gpu_surface_state() == State::unavailable);
    HWND second = make_parent();
    {
        const Environment allow(allow_software, "1");
        e.host->attach_to_parent(second);
    }
    CHECK(e.host->is_gpu_backed());
    CHECK(e.cover() == nullptr);
    e.recolour(0x3050F0, 0xF0E020);
    CHECK(e.shows_scene());
    e.host->detach();
    DestroyWindow(second);
}

FRAMEWORK_TEST(an_editor_whose_window_is_destroyed_has_no_surface) {
    const Environment allow(allow_software, "1");
    Editor e(true);
    e.host->attach_to_parent(e.parent);
    if (!has_gpu(e)) return;
    DestroyWindow(e.parent);
    CHECK(e.host->gpu_surface() == nullptr);
    CHECK(e.host->gpu_surface_state() == State::unavailable);
    CHECK(!e.host->present_first_frame());
}

// A view may detach, move or close the editor from inside its own paint, and
// the rest of the tree still draws afterwards.
FRAMEWORK_TEST(painting_may_detach_or_close_the_editor) {
    const Environment allow(allow_software, "1");
    for (const bool use_gpu : {false, true}) {
        for (const bool capture : {false, true}) {
            const auto paint = [&](PluginViewHost& host) {
                if (capture) return !host.capture_back_buffer_png().empty();
                return host.present_first_frame();
            };
            Editor e(use_gpu);
            e.host->attach_to_parent(e.parent);
            if (use_gpu && !has_gpu(e)) return;
            CHECK(e.shows_scene());

            e.root.next_paint = [&] { e.host->detach(); };
            paint(*e.host);
            CHECK(!e.root.next_paint);
            CHECK(!e.host->is_attached());
            CHECK(e.host->gpu_surface() == nullptr);
            e.host->attach_to_parent(e.parent);
            CHECK(e.host->is_gpu_backed() == use_gpu);
            e.recolour(0x3050F0, 0xF0E020);
            CHECK(e.shows_scene());

            HWND second = make_parent();
            e.root.next_paint = [&] { e.host->attach_to_parent(second); };
            paint(*e.host);
            CHECK(GetParent(e.window()) == second);
            CHECK(run_until([&] { return e.host->is_gpu_backed() == use_gpu; }, 5));
            CHECK(e.host->gpu_surface_state() == (use_gpu ? State::ready : State::unavailable));
            e.recolour(0x102030, 0xE0D0C0);
            CHECK(e.shows_scene());
            e.host->attach_to_parent(e.parent);
            DestroyWindow(second);
            CHECK(e.shows_scene());

            e.root.next_paint = [&] { e.host.reset(); };
            CHECK(!paint(*e.host));
            CHECK(!e.host);
        }
        // The window goes away under the paint, but not the host.
        Editor e(use_gpu);
        e.host->attach_to_parent(e.parent);
        if (use_gpu && !has_gpu(e)) return;
        CHECK(e.shows_scene());
        e.root.next_paint = [&] { DestroyWindow(e.parent); };
        CHECK(!e.host->present_first_frame());
        CHECK(e.host->gpu_surface_state() == State::unavailable);
    }
}

// Layout runs before the paint has a surface to draw in. An editor it moves is
// painted at once, not after the wait that follows a failed frame.
FRAMEWORK_TEST(layout_may_move_the_editor_to_another_window) {
    const Environment allow(allow_software, "1");
    Editor e(true);
    e.host->attach_to_parent(e.parent);
    if (!has_gpu(e)) return;
    CHECK(e.shows_scene());
    e.host->set_design_viewport(400, 300);
    HWND second = make_parent();
    e.root.set_bounds({0, 0, 100, 100});  // for the next layout to undo
    e.root.next_resize = [&] { e.host->attach_to_parent(second); };
    e.host->present_first_frame();
    CHECK(!e.root.next_resize);
    CHECK(GetParent(e.window()) == second);
    CHECK(e.host->present_first_frame());
    CHECK(e.host->is_gpu_backed());
    CHECK(e.shows_scene());
    e.host.reset();
    DestroyWindow(second);
}

}  // namespace

int main() { return framework_test::run_all_on_the_screen(); }
