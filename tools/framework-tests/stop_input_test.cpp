// PluginViewHost::stop_input() in the routing that every editor host shares.
// The macOS and Windows hosts run the same scenes in their own tests.

#include "stopped_input_scenes.hpp"

#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/plugin_key_routing.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/ui_components.hpp>

#include <cstddef>
#include <cstring>
#include <memory>
#include <new>

namespace {

using namespace vellum::view;
using namespace framework_test;

class RoutingHost final : public PluginViewHost {
public:
    explicit RoutingHost(View& root) : pointer(root), root_(root) {
        root.set_frame_clock(&clock);
    }
    ~RoutingHost() override {
        end_press();
        root_.set_frame_clock(nullptr);
    }
    NativeViewHandle native_handle() override { return nullptr; }
    void attach_to_parent(NativeViewHandle) override {}
    void detach() override { end_press(); }
    void repaint() override {}
    void set_size(uint32_t, uint32_t) override {}
    Size get_size() const override { return {120, 80}; }

private:
    bool supports_stop_input() const noexcept override { return true; }
    void end_press() {
        if (pointer.any_held()) pointer.cancel(0, /*buttons_lost=*/true);
    }

public:
    HostPointerSession pointer;
    FrameClock clock;

private:
    View& root_;
};

struct Factory {
    Factory() {
        const auto create = [](View& root, const PluginViewHost::Options&) {
            return std::make_unique<RoutingHost>(root);
        };
        PluginViewHost::set_factory(create);
    }
    ~Factory() { PluginViewHost::clear_factory(); }
};

void open_routing_host(View& root, const std::function<void(InputDriver&)>& steps) {
    const Factory factory;
    auto host = PluginViewHost::create(root, PluginViewHost::Size{120, 80});
    CHECK(host != nullptr);
    if (!host) return;
    HostPointerSession& pointer = static_cast<RoutingHost*>(host.get())->pointer;
    FrameClock& clock = static_cast<RoutingHost*>(host.get())->clock;
    int handed_on = 0;
    InputDriver driver;
    driver.host = host.get();
    driver.move = [&](float x, float y) { pointer.motion({x, y}, 0, 0); };
    driver.press = [&](float x, float y) { pointer.press({x, y}, MouseButton::left, 0, 1); };
    driver.drag = [&](float x, float y) { pointer.motion({x, y}, 0, 1); };
    driver.release = [&](float x, float y) { pointer.release({x, y}, MouseButton::left, 0); };
    driver.wheel = [&] { deliver_mouse_wheel(root, {60, 40}, 0, 1, WheelHost{}); };
    driver.key = [&] {
        PluginKeyOffer offer;
        offer.key.key = KeyCode::a;
        offer.key.is_down = true;
        if (route_editor_key(root, offer, [] { return true; }) ==
            PluginKeyDisposition::forward_to_host)
            ++handed_on;
    };
    driver.keys_handed_on = [&] { return handed_on; };
    driver.frames = [&] {
        advance_host_frame(&root, clock, 1.0f / 60);
        (void)settle_stationary_hover_for_frame(root, false);
    };
    driver.close = [&] { host.reset(); };
    steps(driver);
}

FRAMEWORK_TEST(no_view_hears_input_after_it_was_stopped) {
    check_stopped_input(open_routing_host);
}

// The event that is being handled may finish; the next one may not start.
FRAMEWORK_TEST(a_callback_may_stop_input_itself) {
    View root;
    root.set_bounds({0, 0, 120, 80});
    int calls = 0;
    auto owned = std::make_unique<View>();
    View* view = owned.get();
    framework_test::place(*view, {0, 0, 120, 80});
    root.add_child(std::move(owned));
    open_routing_host(root, [&](InputDriver& driver) {
        view->on_pointer_event = [&](const MouseEvent& event) {
            ++calls;
            if (event.isPress()) driver.host->stop_input();
        };
        driver.press(60, 40);
        CHECK(calls >= 1);
        const int before = calls;
        driver.drag(60, 20);
        driver.release(60, 20);
        driver.close();
        CHECK(calls == before);
    });
}

// An open dropdown takes no choice any more, and leaves with its view.
FRAMEWORK_TEST(an_open_dropdown_is_forgotten) {
    for (const bool stop : {true, false}) {
        int choices = 0;
        View root;
        root.set_bounds({0, 0, 120, 80});
        auto owned = std::make_unique<ComboBox>();
        ComboBox* combo = owned.get();
        combo->set_items({"one", "two", "three"});
        combo->on_change = [&](int) { ++choices; };
        framework_test::place(*combo, {0, 0, 120, 20});
        root.add_child(std::move(owned));
        open_routing_host(root, [&](InputDriver& driver) {
            driver.press(60, 10);
            driver.release(60, 10);
            CHECK(ComboBox::active_popup_in(root) == combo);
            float x = 0, y = 0, w = 0, h = 0;
            CHECK(combo->dropdown_window_rect(x, y, w, h));
            if (stop) CHECK(driver.host->stop_input());
            driver.press(x + w / 2, y + h - 4);
            driver.release(x + w / 2, y + h - 4);
            CHECK(choices == (stop ? 0 : 1));
            CHECK(ComboBox::active_popup_in(root) == nullptr);
            CHECK(focused_input_under_root(root) == nullptr);
            const auto removed = root.remove_child(combo);
            CHECK(removed != nullptr);
            CHECK(choices == (stop ? 0 : 1));
        });
    }
}

// Files dragged over the editor from outside.
FRAMEWORK_TEST(a_drop_from_outside_ends_with_the_input) {
    for (const bool stop : {true, false}) {
        int calls = 0;
        InputListener root(calls, InputScene::press);
        root.set_bounds({0, 0, 120, 80});
        open_routing_host(root, [&](InputDriver& driver) {
            DragSession session;
            DropData files;
            files.type = DropData::Type::files;
            files.file_paths = {"/tmp/a.wav"};
            CHECK(dispatch_drag_enter(root, session, files, {60, 40}));
            const int before = calls;
            CHECK(before > 0);
            if (stop) CHECK(driver.host->stop_input());
            CHECK(dispatch_drag_enter(root, session, files, {50, 40}) == !stop);
            CHECK(dispatch_drop(root, session, files, {50, 40}) == !stop);
            dispatch_drag_exit(root, session);
            CHECK((calls == before) == stop);
        });
    }
}

// Two editors in one process share the focus slot, and one of them may stop.
FRAMEWORK_TEST(another_editor_keeps_its_input) {
    int stopped_calls = 0;
    int calls = 0;
    InputListener stopped(stopped_calls, InputScene::text_focus);
    InputListener other(calls, InputScene::text_focus);
    stopped.set_bounds({0, 0, 120, 80});
    other.set_bounds({0, 0, 120, 80});
    open_routing_host(stopped, [&](InputDriver& first) {
        open_routing_host(other, [&](InputDriver& second) {
            first.press(60, 40);
            first.release(60, 40);
            second.press(60, 40);
            CHECK(first.host->stop_input());
            const int before = stopped_calls;
            calls = 0;
            first.move(10, 10);
            second.drag(60, 20);
            second.release(60, 20);
            second.key();
            CHECK(second.keys_handed_on() == 0);
            CHECK(calls >= 3);
            CHECK(stopped_calls == before);
            CHECK(!second.host->input_stopped());
        });
    });
}

// A view can outlive its host without being told: only a host from create()
// takes itself off the tree. The dead host's memory is filled so that a view
// that still asks it reads "stopped" and drops the gesture without a callback.
FRAMEWORK_TEST(a_dying_view_does_not_ask_a_dead_host) {
    int began = 0;
    int cancelled = 0;
    auto root = std::make_unique<View>();
    root->set_bounds({0, 0, 120, 80});
    auto pan = std::make_unique<PanRecognizer>();
    pan->set_min_distance(2);
    pan->on_began = [&](GestureRecognizer&) { ++began; };
    pan->on_cancelled = [&](GestureRecognizer&) { ++cancelled; };
    root->add_gesture_recognizer(std::move(pan));

    alignas(RoutingHost) std::byte memory[sizeof(RoutingHost)];
    auto* host = new (memory) RoutingHost(*root);
    root->set_plugin_view_host(host);
    HostPointerSession pointer(*root);
    pointer.press({60, 40}, MouseButton::left, 0, 1);
    pointer.motion({60, 20}, 0, 1);
    CHECK(began == 1);

    host->~RoutingHost();
    std::memset(memory, 1, sizeof(memory));
    root.reset();
    CHECK(cancelled == 1);
}

// A host that does not say it can stop its input is not taken at its word.
FRAMEWORK_TEST(a_host_without_support_says_so) {
    class Plain final : public PluginViewHost {
    public:
        NativeViewHandle native_handle() override { return nullptr; }
        void attach_to_parent(NativeViewHandle) override {}
        void detach() override {}
        void repaint() override {}
        void set_size(uint32_t, uint32_t) override {}
        Size get_size() const override { return {}; }
    } host;
    CHECK(!host.stop_input());
    CHECK(host.input_stopped());
}

} // namespace

int main() { return framework_test::run_all(); }
