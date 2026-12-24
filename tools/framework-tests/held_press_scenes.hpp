// What an editor window has to survive while the pointer holds one of its
// controls: the same two scenes, driven through the macOS and the Windows host.
#pragma once

#include "framework_test.hpp"
#include "test_layout.hpp"

#include <vellum/state/store.hpp>
#include <vellum/view/scripted_ui.hpp>
#include <vellum/view/widget_bridge.hpp>
#include <vellum/view/widgets.hpp>

#include <functional>
#include <memory>
#include <string>

namespace framework_test {

// How a platform's test sends the pointer, in root coordinates, and closes the
// editor.
struct HeldPressDriver {
    std::function<void(float x, float y)> press;
    std::function<void(float x, float y)> drag;
    std::function<void(float x, float y)> release;
    std::function<void()> close;
};

struct HeldKnobCounts {
    int begins = 0;
    int ends = 0;
    int writes = 0;
};

// A reload replaces the script and every view it made while one of them holds
// the press. The host must not reach the old view again: not for the rest of
// the drag, and not when the editor then closes. `open` opens an editor on the root
// it is given and runs the steps.
inline void check_reload_during_a_press(
    bool goes_on, const std::function<void(vellum::view::View& root,
                                           const std::function<void(HeldPressDriver&)>& steps)>& open) {
    using namespace vellum::view;
    View root;
    root.set_bounds({0, 0, 120, 80});
    vellum::state::StateStore store;
    ScriptedUiOptions options;
    options.script_source = "createKnob('k', 0, 0, 120, 80);";
    options.script_name = "panel.js";
    options.enable_theme_reload = false;
    ScriptedUiSession session(root, store, options);
    std::string error;
    CHECK(session.load(&error));
    const auto knob = [&] {
        auto* bridge = session.bridge();
        return bridge ? dynamic_cast<Knob*>(bridge->widget("k")) : nullptr;
    };
    if (!knob()) {
        CHECK(!"the script made no knob");
        return;
    }
    place(*knob(), {0, 0, 120, 80});
    HeldKnobCounts old_counts;
    HeldKnobCounts new_counts;
    const auto listen = [&](HeldKnobCounts& counts) {
        knob()->on_gesture_begin = [&counts] { ++counts.begins; };
        knob()->on_gesture_end = [&counts] { ++counts.ends; };
        knob()->on_change = [&counts](float) { ++counts.writes; };
    };
    listen(old_counts);
    open(root, [&](HeldPressDriver& driver) {
        driver.press(60, 40);
        driver.drag(60, 30);
        CHECK(old_counts.begins == 1);
        CHECK(old_counts.writes > 0);
        const auto old_view = knob()->import_binding_lifetime_token();
        CHECK(session.reload(&error));
        // The session may keep a replaced realm until its next poll.
        for (int i = 0; i < 4 && !old_view.expired(); ++i) session.poll();
        CHECK(old_view.expired());
        if (!knob()) {
            CHECK(!"the reloaded script made no knob");
            return;
        }
        place(*knob(), {0, 0, 120, 80});
        listen(new_counts);
        const auto after_reload = old_counts;
        if (goes_on) {
            driver.drag(60, 20);
            driver.release(60, 20);
        }
        driver.close();
        CHECK(old_counts.ends == after_reload.ends);
        CHECK(old_counts.writes == after_reload.writes);
        // The new knob never had the press.
        CHECK(new_counts.begins == 0);
        CHECK(new_counts.ends == 0);
        CHECK(new_counts.writes == 0);
    });
}

// A plug-in framework ends the parameter gestures of a closing editor first,
// and then closes the window, which cancels the press. The host application
// hears one end, and no value after it.
inline void check_close_after_the_gestures_ended(
    const std::function<void(vellum::view::View& root,
                             const std::function<void(HeldPressDriver&)>& steps)>& open) {
    using namespace vellum::view;
    constexpr vellum::state::ParamID gain = 7;
    vellum::state::StateStore store;
    store.add_parameter({.id = gain, .name = "Gain", .range = {0.0f, 1.0f, 0.5f}});
    int begins = 0;
    int ends = 0;
    store.set_gesture_callbacks([&](vellum::state::ParamID) { ++begins; },
                                [&](vellum::state::ParamID) { ++ends; });
    View root;
    root.set_bounds({0, 0, 120, 80});
    auto owned = std::make_unique<Knob>();
    Knob* knob = owned.get();
    int writes = 0;
    knob->on_gesture_begin = [&] { store.begin_gesture(gain); };
    knob->on_gesture_end = [&] { store.end_gesture(gain); };
    knob->on_change = [&](float value) {
        ++writes;
        store.set_normalized(gain, value);
    };
    root.add_child(std::move(owned));
    place(*knob, {0, 0, 120, 80});
    open(root, [&](HeldPressDriver& driver) {
        driver.press(60, 40);
        driver.drag(60, 30);
        CHECK(begins == 1);
        CHECK(ends == 0);
        CHECK(writes > 0);
        store.release_open_gestures();
        CHECK(ends == 1);
        const int written = writes;
        const float value = store.get_normalized(gain);
        driver.close();
        CHECK(begins == 1);
        CHECK(ends == 1);
        CHECK(writes == written);
        CHECK(store.get_normalized(gain) == value);
    });
}

} // namespace framework_test
