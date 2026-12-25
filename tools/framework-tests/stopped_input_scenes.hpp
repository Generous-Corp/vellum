// PluginViewHost::stop_input() while the user is in the middle of something:
// the same scenes, driven through the macOS and the Windows host and through the
// shared routing alone. Each also runs without the call, to show that the views
// would have heard something.
#pragma once

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/view/drag_drop.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/gesture.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include <cstdio>
#include <functional>
#include <memory>
#include <thread>

namespace framework_test {

// How a test sends input to an open editor, in root coordinates.
struct InputDriver {
    vellum::view::PluginViewHost* host = nullptr;
    std::function<void(float x, float y)> move;  // no button held
    std::function<void(float x, float y)> press;
    std::function<void(float x, float y)> drag;
    std::function<void(float x, float y)> release;
    std::function<void()> wheel;
    // A letter, to the window that has the keyboard.
    std::function<void()> key;
    // How many of those presses the host application got.
    std::function<int()> keys_handed_on;
    // Long enough for a few frames.
    std::function<void()> frames;
    std::function<void()> close;
};

enum class InputScene { hover, press, drag, pan, long_press, text_focus, tree_drag };
enum class InputEnd { close, detach, remove_view };

// Counts everything the user can cause.
class InputListener final : public vellum::view::View, public vellum::view::DropReceiver {
public:
    explicit InputListener(int& calls, InputScene scene) : calls_(calls), scene_(scene) {
        using namespace vellum::view;
        set_focusable(scene == InputScene::text_focus);
        on_pointer_event = [this](const MouseEvent&) { ++calls_; };
        on_click = [this] { ++calls_; };
        const auto count = [this](GestureRecognizer&) { ++calls_; };
        const auto listen = [&](GestureRecognizer& recognizer) {
            recognizer.on_began = count;
            recognizer.on_changed = count;
            recognizer.on_ended = count;
            recognizer.on_cancelled = count;
        };
        if (scene == InputScene::pan) {
            auto pan = std::make_unique<PanRecognizer>();
            pan->set_min_distance(2);
            listen(add_gesture_recognizer(std::move(pan)));
        } else if (scene == InputScene::long_press) {
            auto hold = std::make_unique<LongPressRecognizer>();
            hold->set_min_duration(60);  // until make_long_press_due()
            hold_ = hold.get();
            listen(add_gesture_recognizer(std::move(hold)));
        }
    }
    // The next step of a frame that still advances the press begins it.
    void make_long_press_due() { hold_->set_min_duration(0); }
    void on_mouse_down(vellum::view::Point) override {
        ++calls_;
        if (scene_ != InputScene::tree_drag) return;
        vellum::view::DropData data;
        data.text = "row";
        start_drag(std::move(data));
    }
    void on_mouse_drag(vellum::view::Point at) override {
        ++calls_;
        if (scene_ == InputScene::tree_drag) drag_to(at);
    }
    void on_mouse_up(vellum::view::Point) override { ++calls_; }
    void on_mouse_cancel(vellum::view::Point) override { ++calls_; }
    void on_mouse_enter() override { ++calls_; }
    void on_mouse_leave() override { ++calls_; }
    void on_hover_move(vellum::view::Point) override { ++calls_; }
    bool on_key_event(const vellum::view::KeyEvent&) override {
        ++calls_;
        return true;
    }
    void on_text_input(const vellum::view::TextInputEvent&) override { ++calls_; }
    bool accepts_text_input() const override { return scene_ == InputScene::text_focus; }
    void on_focus_changed(bool gained) override {
        ++calls_;
        View::on_focus_changed(gained);
    }
    void on_modifier_keys_changed(vellum::view::Modifiers) override { ++calls_; }
    void on_gesture_event(const vellum::view::GestureEvent&) override { ++calls_; }
    bool accept_drag(const vellum::view::DropData&, vellum::view::Point) override {
        ++calls_;
        return true;
    }
    void leave_drag() override { ++calls_; }
    bool accept_drop(const vellum::view::DropData&, vellum::view::Point) override {
        ++calls_;
        return true;
    }

private:
    int& calls_;
    InputScene scene_;
    vellum::view::LongPressRecognizer* hold_ = nullptr;
};

using OpenEditor = std::function<void(vellum::view::View& root,
                                      const std::function<void(InputDriver&)>& steps)>;

inline void check_input_scene(const OpenEditor& open, InputScene scene, InputEnd end,
                              bool more_input, bool on_root, bool stop) {
    using namespace vellum::view;
    int calls = 0;
    {
        View plain;
        InputListener listening_root(calls, scene);
        View& root = on_root ? static_cast<View&>(listening_root) : plain;
        root.set_bounds({0, 0, 120, 80});
        InputListener* child = nullptr;
        if (!on_root) {
            auto owned = std::make_unique<InputListener>(calls, scene);
            child = owned.get();
            place(*child, {0, 0, 120, 80});
            root.add_child(std::move(owned));
        }
        std::unique_ptr<View> removed;
        open(root, [&](InputDriver& driver) {
            calls = 0;
            if (scene == InputScene::hover) {
                driver.move(60, 40);
            } else {
                driver.press(60, 40);
                if (scene == InputScene::text_focus) {
                    driver.release(60, 40);
                    driver.frames();
                } else if (scene != InputScene::press && scene != InputScene::long_press) {
                    driver.drag(60, 30);
                    driver.drag(60, 25);
                }
            }
            CHECK(calls > 0);
            const int before = calls;
            const int handed_on = driver.keys_handed_on();
            const auto stop_input = [&] {
                bool supported = false;
                std::thread([&] { supported = driver.host->stop_input(); }).join();
                CHECK(supported);
                CHECK(driver.host->input_stopped());
                CHECK(calls == before);
            };
            if (scene == InputScene::long_press && more_input) {
                // In the middle of a frame: advancing the press is the next thing
                // that frame does, so nothing else can forget the press first.
                FrameClock* clock = root.frame_clock();
                CHECK(clock != nullptr);
                if (!clock) return;
                bool due = false;
                const int id = clock->subscribe([&](float) {
                    if (stop) stop_input();
                    (child ? *child : listening_root).make_long_press_due();
                    due = true;
                    return false;
                });
                // The first frame can be late on a busy machine.
                for (int wait = 0; wait < 200 && !due; ++wait) driver.frames();
                CHECK(due);
                if (!due) clock->unsubscribe(id);
                CHECK((calls > before) == !stop);
            } else if (stop) {
                stop_input();
            }
            if (more_input) {
                driver.frames();
                if (scene == InputScene::text_focus) {
                    driver.key();
                    CHECK(driver.keys_handed_on() == handed_on + (stop ? 1 : 0));
                } else if (scene != InputScene::hover) {
                    driver.drag(60, 20);
                    driver.release(60, 20);
                }
                driver.wheel();
                driver.move(10, 10);
                driver.frames();
            }
            if (end == InputEnd::remove_view && child) removed = root.remove_child(child);
            if (end == InputEnd::detach) driver.host->detach();
            driver.close();
            // Without the call: the rest of the input arrives, or the end of the
            // press does, or the drag inside the tree leaves its receiver.
            const bool ends_aloud =
                scene == InputScene::pan ||
                ((scene == InputScene::press || scene == InputScene::drag) &&
                 end != InputEnd::remove_view) ||
                (scene == InputScene::tree_drag && end == InputEnd::remove_view);
            const bool as_expected =
                stop ? calls == before : calls > before || !(more_input || ends_aloud);
            if (!as_expected)
                std::fprintf(stderr, "scene %d end %d more %d root %d stop %d: %d calls, then %d\n",
                             static_cast<int>(scene), static_cast<int>(end), more_input, on_root,
                             stop, before, calls);
            CHECK(as_expected);
            if (stop) calls = 0;
        });
    }
    // The views themselves are gone now.
    if (stop) CHECK(calls == 0);
}

inline void check_stopped_input(const OpenEditor& open) {
    for (const auto scene : {InputScene::hover, InputScene::press, InputScene::drag, InputScene::pan,
                             InputScene::long_press, InputScene::text_focus, InputScene::tree_drag})
        for (const auto end : {InputEnd::close, InputEnd::detach, InputEnd::remove_view})
            for (const bool more_input : {true, false})
                for (const bool on_root : {false, true})
                    for (const bool stop : {true, false}) {
                        if (on_root && end == InputEnd::remove_view) continue;
                        check_input_scene(open, scene, end, more_input, on_root, stop);
                    }
}

} // namespace framework_test
