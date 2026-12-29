// The Windows editor window's frame timer: scripts are polled, the frame clock
// runs at wall-clock speed, and everything stops with the attachment.

#include "framework_test.hpp"

#include <vellum/platform/win32_sane.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/view.hpp>

#include <chrono>
#include <cmath>
#include <functional>
#include <memory>
#include <utility>

using namespace vellum::view;

namespace {

double seconds_since(std::chrono::steady_clock::time_point start) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
}

int g_frame_timers = 0;  // frame timer messages this loop has seen

// Runs the message loop until `done` or for `seconds`; returns whether done.
bool run_until(const std::function<bool()>& done, double seconds) {
    const auto start = std::chrono::steady_clock::now();
    while (!done()) {
        if (seconds_since(start) > seconds) return false;
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            if (message.message == WM_TIMER && message.wParam == 2) ++g_frame_timers;
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 5, QS_ALLINPUT);
    }
    return true;
}
void run_for(double seconds) { run_until([] { return false; }, seconds); }

// Acts when the editor's clock arrives.
struct ClockHook : View {
    void on_frame_clock_changed() override {
        if (frame_clock())
            if (const auto act = std::exchange(on_clock, nullptr)) act();
    }
    std::function<void()> on_clock;
};

struct Mover : View {
    void on_modifier_keys_changed(Modifiers modifiers) override { last_modifiers = modifiers; }
    void on_mouse_event(const MouseEvent&) override {}
    int last_modifiers = -1;
};

struct Editor {
    HWND parent = nullptr;
    HWND child = nullptr;
    View root;
    Mover* pad = nullptr;
    TextEditor* field = nullptr;
    std::unique_ptr<PluginViewHost> host;

    Editor() {
        parent = CreateWindowExW(0, L"STATIC", L"editor parent", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                                 40, 40, 900, 700, nullptr, nullptr, GetModuleHandleW(nullptr),
                                 nullptr);
        root.set_bounds({0, 0, 400, 300});
        auto mover = std::make_unique<Mover>();
        pad = mover.get();
        pad->set_bounds({100, 100, 50, 50});
        root.add_child(std::move(mover));
        auto text = std::make_unique<TextEditor>();
        field = text.get();
        field->set_bounds({10, 10, 150, 30});
        root.add_child(std::move(text));
        PluginViewHost::Options options;
        options.size = {400, 300};
        host = PluginViewHost::create(root, options);
        host->set_scale_factor(1.0f);
        child = static_cast<HWND>(host->native_handle());
    }
    void attach() {
        host->attach_to_parent(parent);
        SetFocus(parent);
    }
    ~Editor() {
        host.reset();
        DestroyWindow(parent);
    }
};

FRAMEWORK_TEST(the_idle_callback_runs_only_while_attached) {
    Editor e;
    int polls = 0;
    e.host->set_idle_callback([&] { ++polls; });
    run_for(0.1);
    CHECK(polls == 0);
    e.attach();
    const auto start = std::chrono::steady_clock::now();
    CHECK(run_until([&] { return polls >= 60; }, 10));
    const double rate = polls / seconds_since(start);
    std::printf("frames per second: %.1f\n", rate);
    CHECK(rate > 25);
    e.host->detach();
    const int at_detach = polls;
    run_for(0.1);
    CHECK(polls == at_detach);
    e.host->attach_to_parent(e.parent);
    CHECK(run_until([&] { return polls > at_detach; }, 5));
}

FRAMEWORK_TEST(the_frame_clock_keeps_wall_clock_time) {
    Editor e;
    CHECK(e.root.frame_clock() == nullptr);
    e.attach();
    FrameClock* clock = e.root.frame_clock();
    CHECK(clock != nullptr);
    if (!clock) return;
    float total = 0;
    int ticks = 0;
    const int id = clock->subscribe([&](float dt) {
        total += dt;
        ++ticks;
        return true;
    });
    CHECK(run_until([&] { return ticks > 0; }, 5));
    total = 0;
    const auto start = std::chrono::steady_clock::now();
    run_for(0.6);
    const double wall = seconds_since(start);
    std::printf("clock %.3f s in %.3f s, %d ticks\n", total, wall, ticks);
    CHECK(std::abs(total - wall) < 0.15);
    clock->unsubscribe(id);
    e.host->detach();
    CHECK(e.root.frame_clock() == nullptr);
}

FRAMEWORK_TEST(an_editor_in_a_hidden_window_rests) {
    Editor e;
    int polls = 0;
    e.host->set_idle_callback([&] { ++polls; });
    e.attach();
    CHECK(run_until([&] { return polls > 0; }, 5));
    ShowWindow(e.parent, SW_HIDE);
    const int hidden_at = polls;
    run_for(0.1);
    CHECK(polls == hidden_at);
    // The timer slows down too, so a hidden editor hardly wakes its host.
    const int timers_at = g_frame_timers;
    run_for(1.0);
    std::printf("frame timers in a hidden second: %d\n", g_frame_timers - timers_at);
    CHECK(g_frame_timers - timers_at <= 8);
    CHECK(polls == hidden_at);
    ShowWindow(e.parent, SW_SHOW);
    CHECK(run_until([&] { return polls > hidden_at; }, 5));
    // And it is back at full speed.
    const int shown_at = polls;
    const auto start = std::chrono::steady_clock::now();
    CHECK(run_until([&] { return polls >= shown_at + 40; }, 10));
    CHECK(40 / seconds_since(start) > 25);
}

FRAMEWORK_TEST(a_view_may_detach_or_close_the_editor_when_its_clock_arrives) {
    Editor e;
    auto owned = std::make_unique<ClockHook>();
    ClockHook* hook = owned.get();
    e.root.add_child(std::move(owned));
    int polls = 0;
    e.host->set_idle_callback([&] { ++polls; });
    hook->on_clock = [&] {
        e.host->detach();
        ValidateRect(e.child, nullptr);
    };
    e.attach();
    CHECK(!e.host->is_attached());
    CHECK(!IsWindowVisible(e.child));
    // Nothing asks a detached editor to paint.
    CHECK(GetUpdateRect(e.child, nullptr, FALSE) == FALSE);
    run_for(0.1);
    CHECK(polls == 0);
    hook->on_clock = [&] { e.host.reset(); };
    e.host->attach_to_parent(e.parent);
    CHECK(!IsWindow(e.child));
}

FRAMEWORK_TEST(a_callback_may_detach_or_close_the_editor) {
    Editor e;
    int polls = 0;
    e.host->set_idle_callback([&] {
        ++polls;
        e.host->detach();
    });
    e.attach();
    run_for(0.15);
    CHECK(polls == 1);
    e.host->set_idle_callback([&] {
        ++polls;
        e.host.reset();
    });
    e.host->attach_to_parent(e.parent);
    run_for(0.15);
    CHECK(polls == 2);
    CHECK(!IsWindow(e.child));
}

FRAMEWORK_TEST(a_nested_message_loop_runs_no_second_frame) {
    Editor e;
    int depth = 0, deepest = 0, polls = 0;
    e.host->set_idle_callback([&] {
        ++depth;
        deepest = depth > deepest ? depth : deepest;
        if (++polls == 1) run_for(0.1);
        --depth;
    });
    e.attach();
    CHECK(run_until([&] { return polls > 3; }, 5));
    CHECK(deepest == 1);
}

FRAMEWORK_TEST(a_view_that_moves_under_a_still_pointer_is_hovered) {
    Editor e;
    e.attach();
    // Sent, and checked in the same frame of reference: the runner's own
    // pointer may be anywhere, so its leave message must not come between.
    SendMessageW(e.child, WM_MOUSEMOVE, 0, MAKELPARAM(300, 200));
    CHECK(!e.pad->is_hovered());
    e.pad->set_bounds({290, 190, 50, 50});
    SendMessageW(e.child, WM_TIMER, 2, 0);
    CHECK(e.pad->is_hovered());
}

FRAMEWORK_TEST(a_script_that_focuses_a_field_gets_the_keyboard) {
    Editor e;
    e.attach();
    SetActiveWindow(e.parent);
    SetFocus(e.parent);
    run_for(0.05);
    CHECK(GetFocus() == e.parent);
    e.field->claim_input_focus();
    CHECK(run_until([&] { return GetFocus() == e.child; }, 5));
    e.field->release_input_focus();
    CHECK(run_until([&] { return GetFocus() == e.parent; }, 5));
}

FRAMEWORK_TEST(a_drag_hears_a_modifier_pressed_in_another_window) {
    Editor e;
    e.attach();
    SendMessageW(e.child, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(120, 120));
    BYTE before[256] = {}, now[256] = {};
    GetKeyboardState(before);
    now[VK_SHIFT] = 0x80;
    now[VK_LBUTTON] = 0x80;
    SetKeyboardState(now);
    SendMessageW(e.child, WM_TIMER, 2, 0);
    CHECK(e.pad->last_modifiers == kModShift);
    SetKeyboardState(before);
    SendMessageW(e.child, WM_LBUTTONUP, 0, MAKELPARAM(120, 120));
}

}  // namespace

int main() { return framework_test::run_all(); }
