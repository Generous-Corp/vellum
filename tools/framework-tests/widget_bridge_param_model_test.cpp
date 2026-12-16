// Drives the scripted widget bridge over a vellum::value::ParamModel: the
// parameter functions a script calls reach the model, and getParamMetadata
// finds the model's ParamMetadata. The model is created here, in the test
// executable, and the bridge that casts it to ParamMetadata lives in the
// framework's own library image, so that cast crosses images.

#include "framework_test.hpp"

#include <vellum/state/store.hpp>
#include <vellum/value/in_memory_param_model.hpp>
#include <vellum/value/param_metadata.hpp>
#include <vellum/view/pointer_dispatch.hpp>
#include <vellum/view/script_engine.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/widget_bridge.hpp>
#include <vellum/view/widgets.hpp>

#include <cmath>
#include <stdexcept>
#include <functional>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace {

namespace view = vellum::view;
namespace value = vellum::value;

value::InMemoryParamModel make_model() {
    std::vector<value::ParamSpec> specs;
    specs.push_back({.key = "cutoff", .unit = "Hz", .plain_min = 20.0, .plain_max = 20000.0,
                     .skew = 3.0, .default_normalized = 0.5});
    specs.push_back({.key = "mode", .default_normalized = 0.25, .value_count = 5,
                     .value_labels = {"a", "b", "c", "d", "e"}});
    // 2^24 .. 2^24 + 2: float cannot tell the midpoint from the minimum.
    specs.push_back({.key = "wide", .plain_min = 16777216.0, .plain_max = 16777218.0,
                     .value_count = 3, .value_labels = {"lo", "mid", "hi"}});
    specs.push_back({.key = "curve", .plain_min = 0.0, .plain_max = 100.0, .skew = 2.0,
                     .value_count = 3});
    return value::InMemoryParamModel(std::move(specs));
}

// A ParamModel with no ParamMetadata, forwarding to one that has it.
class PlainModel final : public value::ParamModel {
public:
    explicit PlainModel(value::InMemoryParamModel& inner) : inner_(inner) {}
    value::ParamHandle resolve(std::string_view key) override { return inner_.resolve(key); }
    double normalized(value::ParamHandle p) override { return inner_.normalized(p); }
    void set_normalized(value::ParamHandle p, double n) override { inner_.set_normalized(p, n); }
    void begin(value::ParamHandle p) override { inner_.begin(p); }
    void end(value::ParamHandle p) override { inner_.end(p); }
    std::string display_text(value::ParamHandle p, double n) override { return inner_.display_text(p, n); }
    int value_count(value::ParamHandle p) override { return inner_.value_count(p); }
    value::Subscription subscribe(Listener l) override { return inner_.subscribe(std::move(l)); }
    value::ParamInfo info(value::ParamHandle p) override { return inner_.info(p); }
    double plain(value::ParamHandle p, double n) override { return inner_.plain(p, n); }
    double normalized_from_plain(value::ParamHandle p, double v) override {
        return inner_.normalized_from_plain(p, v);
    }
    std::optional<double> parse_text(value::ParamHandle p, std::string_view t) override {
        return inner_.parse_text(p, t);
    }
    std::optional<double> modulated_normalized(value::ParamHandle p) override {
        return inner_.modulated_normalized(p);
    }

private:
    value::InMemoryParamModel& inner_;
};

struct ModelHarness {
    view::ScriptEngine engine;
    view::View root;
    value::InMemoryParamModel model = make_model();
    view::WidgetBridge bridge;

    ModelHarness() : bridge(engine, root, model) { root.set_bounds({0, 0, 400, 300}); }

    std::string js(const std::string& expression) {
        return engine.evaluate("String(" + expression + ")").toString();
    }
    double number(const std::string& expression) {
        return engine.evaluate("Number(" + expression + ")").getWithDefault<double>(-1.0);
    }
};

bool approx_equal(double a, double b) { return std::abs(a - b) < 1e-6; }

FRAMEWORK_TEST(get_and_set_param_go_through_the_model) {
    ModelHarness h;
    const auto cutoff = h.model.resolve("cutoff");
    CHECK(approx_equal(h.number("getParam('cutoff')"), 0.5));
    h.bridge.load_script("setParam('cutoff', 0.75);");
    CHECK(approx_equal(h.model.normalized(cutoff), 0.75));
    h.model.set_normalized(cutoff, 0.2);
    CHECK(approx_equal(h.number("getParam('cutoff')"), 0.2));
    CHECK(approx_equal(h.number("getParam('missing')"), 0.0));
    h.bridge.load_script("setParam('missing', 0.9);");
    CHECK(approx_equal(h.model.normalized(cutoff), 0.2));
}

FRAMEWORK_TEST(format_and_parse_use_the_model_text) {
    ModelHarness h;
    CHECK(h.js("formatParamValue('mode', 0.5, true)") == "c");
    CHECK(h.js("parseParamValue('mode', 'd').ok") == "true");
    CHECK(approx_equal(h.number("parseParamValue('mode', 'd').normalized"), 0.75));
    CHECK(h.js("parseParamValue('mode', 'banana').ok") == "false");
    CHECK(h.js("formatParamValue('missing', 1)") == "undefined");
    CHECK(h.js("parseParamValue('missing', '1')") == "undefined");
}

FRAMEWORK_TEST(format_keeps_double_precision_for_plain_values) {
    ModelHarness h;
    CHECK(h.js("formatParamValue('wide', 16777216)") == "lo");
    CHECK(h.js("formatParamValue('wide', 16777217)") == "mid");
    CHECK(h.js("formatParamValue('wide', 16777218)") == "hi");
}

FRAMEWORK_TEST(metadata_crosses_into_the_bridge_image) {
    ModelHarness h;
    // skew is reported only when the bridge's metadata_of() finds the model's
    // ParamMetadata, which is a dynamic_cast in the framework's image on an
    // object built in this one.
    CHECK(h.js("getParamMetadata('cutoff').skew") == "3");
    CHECK(approx_equal(h.number("getParamMetadata('cutoff').min"), 20.0));
    CHECK(approx_equal(h.number("getParamMetadata('cutoff').max"), 20000.0));
    CHECK(h.js("getParamMetadata('cutoff').unit") == "Hz");
    CHECK(h.js("getParamMetadata('mode').labels.join(',')") == "a,b,c,d,e");
    CHECK(h.js("getParamMetadata('mode').valueCount") == "5");
    CHECK(h.js("getParamMetadata('missing')") == "undefined");
    // An unevenly spaced discrete axis lists its values instead of a step.
    CHECK(h.js("getParamMetadata('curve').step") == "0");
    CHECK(h.js("getParamMetadata('curve').values.join(',')") == "0,25,100");
    CHECK(h.js("getParamMetadata('cutoff').values") == "undefined");
}

FRAMEWORK_TEST(a_model_without_metadata_reports_what_it_can) {
    view::ScriptEngine engine;
    view::View root;
    auto inner = make_model();
    PlainModel model(inner);
    CHECK(value::metadata_of(model) == nullptr);
    view::WidgetBridge bridge(engine, root, model);
    auto js = [&](const std::string& e) { return engine.evaluate("String(" + e + ")").toString(); };
    CHECK(js("getParamMetadata('cutoff').skew") == "undefined");
    CHECK(js("getParamMetadata('cutoff').max") == "20000");
    CHECK(js("getParamMetadata('mode').labels.join(',')") == "a,b,c,d,e");
}

FRAMEWORK_TEST(sync_from_store_shows_model_values_on_named_widgets) {
    ModelHarness h;
    h.bridge.load_script("createKnob('cutoff', 0, 0, 40, 40); createToggle('mode', 50, 0, 40, 20);");
    h.model.set_normalized(h.model.resolve("cutoff"), 0.6);
    h.model.set_normalized(h.model.resolve("mode"), 1.0);
    h.bridge.sync_from_store();
    auto* knob = dynamic_cast<view::Knob*>(h.bridge.widget("cutoff"));
    auto* toggle = dynamic_cast<view::Toggle*>(h.bridge.widget("mode"));
    CHECK(knob != nullptr && approx_equal(knob->value(), 0.6));
    CHECK(toggle != nullptr && toggle->is_on());
}

FRAMEWORK_TEST(a_store_bridge_keeps_the_store_metadata_and_text) {
    view::ScriptEngine engine;
    view::View root;
    vellum::state::StateStore store;
    store.add_parameter({.id = 7, .name = "Gain", .unit = "dB", .range = {-60.0f, 12.0f, 0.0f}});
    view::WidgetBridge bridge(engine, root, store);
    auto js = [&](const std::string& e) { return engine.evaluate("String(" + e + ")").toString(); };
    CHECK(js("getParamMetadata('Gain').kind") != "undefined");  // the store's full metadata
    CHECK(js("getParamMetadata('Gain').id") == "7");
    // The store formats the plain value it is given, even outside the range.
    CHECK(js("formatParamValue('Gain', 99)").find("99") != std::string::npos);
    bridge.load_script("setParam('Gain', 0.5);");
    CHECK(std::abs(store.get_normalized(7) - 0.5f) < 1e-6f);
    CHECK(js("getParam('Gain')") == "0.5");
}

// A model that counts the gestures that reach it and lets the test set the
// modulation it reports.
FRAMEWORK_TEST(a_bound_knob_follows_the_model_and_drags_as_one_gesture) {
    ModelHarness h;
    int begins = 0;
    int ends = 0;
    h.model.set_gesture_observer([&](value::ParamHandle, bool begun) { (begun ? begins : ends) += 1; });
    h.bridge.load_script("createKnob('k', 0, 0, 48, 48); bindWidgetToParam('k', 'cutoff');");
    CHECK(h.js("isWidgetParamBound('k')") == "true");
    auto* knob = dynamic_cast<view::Knob*>(h.bridge.widget("k"));
    CHECK(knob != nullptr);
    if (knob == nullptr)
        return;
    const auto cutoff = h.model.resolve("cutoff");
    h.model.set_normalized(cutoff, 0.3);
    h.bridge.service_param_bindings();
    CHECK(approx_equal(knob->value(), 0.3));

    h.model.set_modulation_offset(cutoff, 0.2);
    h.bridge.service_param_bindings();
    CHECK(knob->has_modulated_value());
    CHECK(approx_equal(knob->modulated_display_value(), 0.5));

    knob->simulate_drag({24.0f, 40.0f}, {24.0f, 4.0f}, 8);
    CHECK(begins == 1);
    CHECK(ends == 1);
}

FRAMEWORK_TEST(a_model_param_change_reports_no_host_modulation) {
    ModelHarness h;
    h.bridge.load_script("globalThis.seen = [];"
                         "onParamChanged('cutoff', function (p) { seen.push(p); });");
    const auto cutoff = h.model.resolve("cutoff");
    h.bridge.service_param_subscriptions();
    CHECK(h.js("seen.length") == "0");  // subscribing is not a change

    h.model.set_normalized(cutoff, 0.25);
    h.bridge.service_param_subscriptions();
    CHECK(h.js("seen.length") == "1");
    CHECK(h.js("seen[0].hasModulated") == "false");
    CHECK(h.js("seen[0].modulated") == "undefined");
    CHECK(h.js("seen[0].id") == "undefined");
    CHECK(approx_equal(h.number("seen[0].normalized"), 0.25));
    CHECK(approx_equal(h.number("seen[0].value"), h.model.plain(cutoff, 0.25)));
    CHECK(approx_equal(h.number("seen[0].max"), 20000.0));
    CHECK(h.js("seen[0].playing") == "null");

    h.model.set_modulation_offset(cutoff, 0.1);
    h.bridge.service_param_subscriptions();
    CHECK(h.js("seen.length") == "2");
    CHECK(approx_equal(h.number("seen[1].playing"), 0.35));
}

FRAMEWORK_TEST(a_model_plain_value_comes_from_metadata_when_it_has_it) {
    ModelHarness h;
    h.bridge.load_script("globalThis.seen = [];"
                         "onParamChanged('cutoff', function (p) { seen.push(p.value); });");
    const auto cutoff = h.model.resolve("cutoff");
    // An exact plain write is reported exactly, not through the curve.
    value::metadata_of(h.model)->set_plain_value(cutoff, 440.0);
    h.bridge.service_param_subscriptions();
    CHECK(h.js("seen[0]") == "440");

    view::ScriptEngine engine;
    view::View root;
    auto inner = make_model();
    PlainModel plain(inner);
    view::WidgetBridge bridge(engine, root, plain);
    bridge.load_script("globalThis.seen = [];"
                       "onParamChanged('cutoff', function (p) { seen.push(p.value); });");
    // 0.5 is the default, so move to another value to make a change.
    inner.set_normalized(inner.resolve("cutoff"), 0.3);
    bridge.service_param_subscriptions();
    CHECK(std::abs(engine.evaluate("seen[0]").getWithDefault<double>(-1.0) -
                   static_cast<float>(inner.plain(inner.resolve("cutoff"), 0.3))) < 1e-3);
}

// A scripted control that sets a parameter on every pointer move, with no
// gesture of its own: the bare drag a host must still see as one gesture.
struct ScriptedDrag {
    ModelHarness h;
    int begins = 0;
    int ends = 0;
    view::View* pad = nullptr;

    explicit ScriptedDrag(const std::string& extra = "") {
        h.model.set_gesture_observer(
            [this](value::ParamHandle, bool begun) { (begun ? begins : ends) += 1; });
        h.bridge.load_script(
            "createPanel('pad', '');"
            "globalThis.moves = 0;"
            "on('pad', 'pointerdown', function () {});"
            "on('pad', 'pointermove', function () { moves += 1; setParam('cutoff', moves / 10); });" +
            extra);
        pad = h.bridge.widget("pad");
        if (pad != nullptr)
            pad->set_bounds({0, 0, 200, 200});
    }
    void press(int pointer = 0) {
        view::PointerAttributes a;
        a.pointer_id = pointer;
        view::deliver_mouse_down(h.root, pad, {20, 20}, 0, 1, true, view::MouseButton::left, {}, a);
    }
    void move(int steps, int pointer = 0) {
        view::PointerAttributes a;
        a.pointer_id = pointer;
        for (int i = 1; i <= steps; ++i)
            view::deliver_mouse_drag(h.root, pad, {20.0f + i, 20.0f}, 0, 1,
                                     view::MouseButton::left, a);
    }
    void release(int pointer = 0) {
        view::PointerAttributes a;
        a.pointer_id = pointer;
        view::deliver_mouse_up(h.root, pad, {28, 20}, 0, 1, {}, view::MouseButton::left, a);
    }
};

FRAMEWORK_TEST(a_bare_scripted_drag_reaches_the_model_as_one_gesture) {
    ScriptedDrag d;
    CHECK(d.pad != nullptr);
    if (d.pad == nullptr)
        return;
    d.press();
    d.move(8);
    CHECK(d.h.number("moves") == 8);  // control: the handler ran for every move
    CHECK(d.begins == 1);
    CHECK(d.ends == 0);
    d.release();
    CHECK(d.begins == 1);
    CHECK(d.ends == 1);
    CHECK(d.h.model.gesture_depth(d.h.model.resolve("cutoff")) == 0);
}

FRAMEWORK_TEST(a_set_param_with_no_pointer_down_opens_no_gesture) {
    ScriptedDrag d;
    d.h.bridge.load_script("setParam('cutoff', 0.3); setParam('cutoff', 0.4);");
    CHECK(approx_equal(d.h.model.normalized(d.h.model.resolve("cutoff")), 0.4));
    CHECK(d.begins == 0);
    // After a drag ends, a later bare edit is bare again.
    d.press();
    d.move(2);
    d.release();
    d.h.bridge.load_script("setParam('cutoff', 0.9);");
    CHECK(d.begins == 1);
    CHECK(d.ends == 1);
}

FRAMEWORK_TEST(a_cancelled_scripted_drag_ends_its_gesture) {
    ScriptedDrag d;
    d.press();
    d.move(3);
    CHECK(d.begins == 1);
    view::deliver_mouse_cancel(d.h.root, d.pad, {23, 20}, 0, 1, view::MouseButton::left);
    CHECK(d.ends == 1);
    CHECK(d.h.model.gesture_depth(d.h.model.resolve("cutoff")) == 0);
}

FRAMEWORK_TEST(losing_pointer_capture_ends_a_scripted_drag) {
    ScriptedDrag d;
    d.press();
    d.move(3);
    CHECK(d.begins == 1);
    d.h.bridge.load_script("nativeSetPointerCapture('pad', 0); nativeReleasePointerCapture('pad', 0);");
    CHECK(d.ends == 1);
    CHECK(d.h.model.gesture_depth(d.h.model.resolve("cutoff")) == 0);
    // The release that follows finds nothing open.
    d.release();
    CHECK(d.ends == 1);
}

FRAMEWORK_TEST(a_scripted_drag_on_two_parameters_is_one_gesture_each) {
    ScriptedDrag d("on('pad', 'pointerup', function () { setParam('mode', 1); });");
    d.press();
    d.move(4);
    d.release();
    CHECK(d.begins == 2);
    CHECK(d.ends == 2);
}

FRAMEWORK_TEST(a_scripted_drag_composes_with_an_explicit_gesture) {
    ScriptedDrag d;
    const auto cutoff = d.h.model.resolve("cutoff");
    d.press();
    d.h.model.begin(cutoff);  // something else holds the same parameter
    d.move(4);
    d.release();
    CHECK(d.begins == 1);
    CHECK(d.ends == 0);
    d.h.model.end(cutoff);
    CHECK(d.ends == 1);
}

FRAMEWORK_TEST(a_second_pointer_keeps_the_drag_open_until_both_release) {
    ScriptedDrag d;
    d.press(0);
    d.press(1);
    d.move(3, 0);
    d.release(0);
    CHECK(d.ends == 0);
    d.release(1);
    CHECK(d.begins == 1);
    CHECK(d.ends == 1);
}

FRAMEWORK_TEST(a_realm_replacement_mid_drag_defers_the_scripted_gesture) {
    ScriptedDrag d;
    d.press();
    d.move(2);
    CHECK(d.begins == 1);
    d.h.bridge.clear_for_realm_replacement([] {});
    CHECK(d.ends == 0);
    d.h.bridge.deliver_deferred_model_gesture_ends();
    CHECK(d.ends == 1);
}

FRAMEWORK_TEST(destroying_the_bridge_mid_drag_ends_the_scripted_gesture) {
    auto model = make_model();
    int ends = 0;
    model.set_gesture_observer([&](value::ParamHandle, bool begun) { ends += begun ? 0 : 1; });
    {
        view::ScriptEngine engine;
        view::View root;
        root.set_bounds({0, 0, 400, 300});
        view::WidgetBridge bridge(engine, root, model);
        bridge.load_script("createPanel('pad', '');"
                           "on('pad', 'pointermove', function () { setParam('cutoff', 0.6); });");
        auto* pad = bridge.widget("pad");
        CHECK(pad != nullptr);
        if (pad == nullptr)
            return;
        pad->set_bounds({0, 0, 200, 200});
        view::deliver_mouse_down(root, pad, {20, 20}, 0);
        view::deliver_mouse_drag(root, pad, {30, 20}, 0);
        CHECK(model.gesture_depth(model.resolve("cutoff")) == 1);
    }
    CHECK(ends == 1);
    CHECK(model.gesture_depth(model.resolve("cutoff")) == 0);
}

FRAMEWORK_TEST(a_realm_replacement_defers_a_model_drag) {
    ModelHarness h;
    int begins = 0;
    int ends = 0;
    h.model.set_gesture_observer([&](value::ParamHandle, bool begun) { (begun ? begins : ends) += 1; });
    h.bridge.load_script("createKnob('k', 0, 0, 48, 48); bindWidgetToParam('k', 'cutoff');");
    auto* knob = dynamic_cast<view::Knob*>(h.bridge.widget("k"));
    CHECK(knob != nullptr);
    if (knob == nullptr)
        return;
    knob->on_gesture_begin();
    CHECK(begins == 1);
    // The replacement, deadline-checked or not, never calls the model.
    h.bridge.clear_for_realm_replacement([] {});
    CHECK(ends == 0);
    CHECK(h.model.gesture_depth(h.model.resolve("cutoff")) == 1);
    // The deferred end is delivered later, once.
    h.bridge.deliver_deferred_model_gesture_ends();
    CHECK(ends == 1);
    CHECK(h.model.gesture_depth(h.model.resolve("cutoff")) == 0);
    h.bridge.deliver_deferred_model_gesture_ends();
    CHECK(ends == 1);
}

// A model whose end() runs a hook, so a test can make it throw or re-enter.
class EndHookModel final : public value::ParamModel {
public:
    explicit EndHookModel(value::InMemoryParamModel& inner) : inner_(inner) {}
    std::function<void()> on_end;
    int end_calls = 0;

    value::ParamHandle resolve(std::string_view key) override { return inner_.resolve(key); }
    double normalized(value::ParamHandle p) override { return inner_.normalized(p); }
    void set_normalized(value::ParamHandle p, double n) override { inner_.set_normalized(p, n); }
    void begin(value::ParamHandle p) override { inner_.begin(p); }
    void end(value::ParamHandle p) override {
        ++end_calls;
        inner_.end(p);
        if (on_end)
            on_end();
    }
    std::string display_text(value::ParamHandle p, double n) override { return inner_.display_text(p, n); }
    int value_count(value::ParamHandle p) override { return inner_.value_count(p); }
    value::Subscription subscribe(Listener l) override { return inner_.subscribe(std::move(l)); }
    value::ParamInfo info(value::ParamHandle p) override { return inner_.info(p); }
    double plain(value::ParamHandle p, double n) override { return inner_.plain(p, n); }
    double normalized_from_plain(value::ParamHandle p, double v) override {
        return inner_.normalized_from_plain(p, v);
    }
    std::optional<double> parse_text(value::ParamHandle p, std::string_view t) override {
        return inner_.parse_text(p, t);
    }
    std::optional<double> modulated_normalized(value::ParamHandle p) override {
        return inner_.modulated_normalized(p);
    }

private:
    value::InMemoryParamModel& inner_;
};

void hold_two_drags(view::WidgetBridge& bridge) {
    bridge.load_script("createKnob('a', 0, 0, 48, 48); bindWidgetToParam('a', 'cutoff');"
                       "createKnob('b', 60, 0, 48, 48); bindWidgetToParam('b', 'mode');");
    for (const char* id : {"a", "b"})
        if (auto* knob = dynamic_cast<view::Knob*>(bridge.widget(id)))
            knob->on_gesture_begin();
}

FRAMEWORK_TEST(a_throwing_deferred_end_still_ends_the_rest) {
    view::ScriptEngine engine;
    view::View root;
    auto inner = make_model();
    EndHookModel model(inner);
    view::WidgetBridge bridge(engine, root, model);
    hold_two_drags(bridge);
    bridge.clear_for_realm_replacement();
    CHECK(model.end_calls == 0);
    model.on_end = [] { throw std::runtime_error("host end failed"); };
    bridge.deliver_deferred_model_gesture_ends();  // must not throw
    CHECK(model.end_calls == 2);
    CHECK(inner.gesture_depth(inner.resolve("cutoff")) == 0);
    CHECK(inner.gesture_depth(inner.resolve("mode")) == 0);
}

FRAMEWORK_TEST(a_reentrant_deferred_end_ends_each_drag_once) {
    view::ScriptEngine engine;
    view::View root;
    auto inner = make_model();
    EndHookModel model(inner);
    view::WidgetBridge bridge(engine, root, model);
    hold_two_drags(bridge);
    bridge.clear_for_realm_replacement();
    model.on_end = [&] { bridge.deliver_deferred_model_gesture_ends(); };
    bridge.deliver_deferred_model_gesture_ends();
    CHECK(model.end_calls == 2);
}

FRAMEWORK_TEST(model_param_changes_keep_double_precision) {
    view::ScriptEngine engine;
    view::View root;
    std::vector<value::ParamSpec> specs;
    specs.push_back({.key = "far", .plain_min = 1.0e9, .plain_max = 1.0e9 + 1.0,
                     .default_normalized = 0.0});
    value::InMemoryParamModel model(std::move(specs));
    view::WidgetBridge bridge(engine, root, model);
    bridge.load_script("globalThis.seen = [];"
                       "onParamChanged('far', function (p) { seen.push(p.value); });");
    const auto far_id = model.resolve("far");
    // 1e9 + 0.25 and 1e9 + 0.75 are the same float, but different doubles.
    model.set_normalized(far_id, 0.25);
    bridge.service_param_subscriptions();
    model.set_normalized(far_id, 0.75);
    bridge.service_param_subscriptions();
    auto js = [&](const std::string& e) { return engine.evaluate(e); };
    CHECK(js("seen.length").getWithDefault<double>(-1.0) == 2.0);
    CHECK(std::abs(js("seen[1] - seen[0]").getWithDefault<double>(0.0) - 0.5) < 1e-6);
}

FRAMEWORK_TEST(a_store_bridge_ignores_a_nan_set_param) {
    view::ScriptEngine engine;
    view::View root;
    vellum::state::StateStore store;
    store.add_parameter({.id = 7, .name = "Gain", .unit = "dB", .range = {-60.0f, 12.0f, 0.0f}});
    view::WidgetBridge bridge(engine, root, store);
    store.set_normalized(7, 0.25f);
    bridge.load_script("setParam('Gain', NaN);");
    CHECK(std::abs(store.get_normalized(7) - 0.25f) < 1e-6f);
}

FRAMEWORK_TEST(a_store_bridge_model_is_found_from_this_image) {
    // The store-built bridge creates its model inside the framework's image;
    // this image's metadata_of() finds the interface on it.
    view::ScriptEngine engine;
    view::View root;
    vellum::state::StateStore store;
    store.add_parameter({.id = 7, .name = "Gain", .range = {-60.0f, 12.0f, 0.0f}});
    view::WidgetBridge bridge(engine, root, store);
    auto* metadata = value::metadata_of(bridge.params());
    CHECK(metadata != nullptr);
    if (metadata != nullptr)
        CHECK(metadata->range(bridge.params().resolve("Gain")).plain_min == -60.0);
}

FRAMEWORK_TEST(a_store_param_change_keeps_its_payload) {
    view::ScriptEngine engine;
    view::View root;
    vellum::state::StateStore store;
    store.add_parameter({.id = 7, .name = "Gain", .unit = "dB", .range = {-60.0f, 12.0f, 0.0f}});
    view::WidgetBridge bridge(engine, root, store);
    bridge.load_script("globalThis.seen = [];"
                       "onParamChanged('Gain', function (p) { seen.push(p); });");
    store.set_value(7, -6.0f);
    store.pump_listeners();
    bridge.service_param_subscriptions();
    auto js = [&](const std::string& e) { return engine.evaluate("String(" + e + ")").toString(); };
    CHECK(js("seen.length") == "1");
    CHECK(js("seen[0].id") == "7");
    CHECK(js("typeof seen[0].modulated") == "number");
    CHECK(js("seen[0].hasModulated") == "undefined");
    CHECK(js("seen[0].value") == "-6");
}

}  // namespace

int main() { return framework_test::run_all(); }
