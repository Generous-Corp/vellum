// Runs a scripted UI session over a vellum::value::ParamModel: its scripts
// reach the model, a reload rebuilds the bridge over the same model, and the
// rejected candidate cannot write to the model.
//
// timing-stress-exempt: the one sleep lets a 1 ms script timer come due before
// the next frame; no duration is measured or asserted.

#include "framework_test.hpp"
#include "../../framework/core/view/src/staged_param_model.hpp"

#include <vellum/state/store.hpp>
#include <vellum/value/in_memory_param_model.hpp>
#include <vellum/value/param_metadata.hpp>
#include <vellum/view/frame_clock.hpp>
#include <vellum/view/host_frame_pump.hpp>
#include <vellum/view/script_event_dispatch.hpp>
#include <vellum/view/scripted_ui.hpp>
#include <vellum/view/parameter_binding.hpp>
#include <vellum/view/design_codegen.hpp>
#include <vellum/view/view.hpp>
#include <vellum/view/view_lifecycle.hpp>
#include <vellum/view/widgets.hpp>

#include <chrono>
#include <cmath>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

namespace {

namespace view = vellum::view;
namespace value = vellum::value;

// Counts the writes and gestures that reach the model it wraps.
class CountingModel : public value::ParamModel {
public:
    explicit CountingModel(value::InMemoryParamModel& inner) : inner_(inner) {}
    int writes = 0;
    int begins = 0;
    int ends = 0;

    value::ParamHandle resolve(std::string_view key) override { return inner_.resolve(key); }
    double normalized(value::ParamHandle p) override { return inner_.normalized(p); }
    void set_normalized(value::ParamHandle p, double n) override {
        ++writes;
        inner_.set_normalized(p, n);
    }
    void begin(value::ParamHandle p) override {
        ++begins;
        inner_.begin(p);
    }
    void end(value::ParamHandle p) override {
        ++ends;
        inner_.end(p);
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

value::InMemoryParamModel make_model() {
    std::vector<value::ParamSpec> specs;
    specs.push_back({.key = "cutoff", .default_normalized = 0.5});
    specs.push_back({.key = "wave", .plain_min = 0.0, .plain_max = 3.0, .default_normalized = 0.0,
                     .value_count = 4, .value_labels = {"sine", "tri", "saw", "square"}});
    return value::InMemoryParamModel(std::move(specs));
}

view::ScriptedUiOptions options_for(std::string source) {
    view::ScriptedUiOptions options;
    options.script_source = std::move(source);
    options.script_name = "panel.js";
    options.enable_hot_reload = false;
    options.enable_theme_reload = false;
    return options;
}

view::ScriptedUiOptions empty_capability_options(std::string source) {
    auto options = options_for(std::move(source));
    options.granted_capabilities = view::CapabilitySet{};
    return options;
}

bool approx_equal(double a, double b) { return std::abs(a - b) < 1e-6; }

FRAMEWORK_TEST(staged_metadata_reads_snapped_writes_and_delivers_each_change_once) {
    auto model = make_model();
    auto staged = view::stage_params(model);
    auto wave = staged->resolve("wave");
    auto* metadata = value::metadata_of(*staged);
    CHECK(metadata != nullptr);
    int notifications = 0;
    auto subscription = staged->subscribe([&](auto, double) { ++notifications; });
    staged->set_normalized(wave, 0.6);
    CHECK(approx_equal(staged->normalized(wave), 2.0 / 3.0));
    CHECK(approx_equal(metadata->plain_value(wave), 2.0));
    staged->set_normalized(wave, 1.0 / 3.0);
    CHECK(approx_equal(staged->normalized(wave), 1.0 / 3.0));
    CHECK(approx_equal(model.normalized(wave), 0.0));
    CHECK(notifications == 2);
    CHECK(staged->accept());
    CHECK(approx_equal(model.normalized(wave), 1.0 / 3.0));
    CHECK(notifications == 2);
    staged->set_normalized(wave, 1.0);
    CHECK(notifications == 3);
    subscription.reset();
    model.set_normalized(wave, 0.0);
    CHECK(notifications == 3);
}

class ReentrantModel final : public CountingModel {
public:
    using CountingModel::CountingModel;
    std::function<void()> after_write;
    std::function<void()> after_begin;
    void begin(value::ParamHandle p) override {
        CountingModel::begin(p);
        if (const auto callback = std::exchange(after_begin, {})) callback();
    }
    void set_normalized(value::ParamHandle p, double n) override {
        CountingModel::set_normalized(p, n);
        auto callback = std::exchange(after_write, {});
        if (callback) callback();
    }
};

FRAMEWORK_TEST(acceptance_does_not_suppress_late_subscribers_or_reentrant_host_changes) {
    auto inner = make_model();
    ReentrantModel model(inner);
    auto staged = view::stage_params(model);
    auto wave = staged->resolve("wave");
    std::vector<double> early, late;
    auto first = staged->subscribe([&](auto, double n) { early.push_back(n); });
    staged->set_normalized(wave, 1.0 / 3.0);
    auto second = staged->subscribe([&](auto, double n) { late.push_back(n); });
    model.after_write = [&] { model.set_normalized(wave, 1.0); };
    CHECK(staged->accept());
    CHECK(early.size() == 2 && early.back() == 1.0);
    CHECK(late.size() == 2 && approx_equal(late.front(), 1.0 / 3.0) && late.back() == 1.0);
}

// A host may close the editor from the parameter change that a script handler
// made, so the session goes while that handler is still running.
FRAMEWORK_TEST(a_script_handler_can_close_its_own_session) {
    auto inner = make_model();
    ReentrantModel model(inner);
    auto root = std::make_unique<view::View>();
    root->set_bounds({0, 0, 300, 200});
    auto session = std::make_unique<view::ScriptedUiSession>(*root, model, options_for(
        "createCol('page', ''); setFlex('page', 'flex_grow', 1); layout();"
        "on('page', 'pointerdown', function () {"
        "  setParam('cutoff', 1); setParam('cutoff', 0.25); layout(); });"));
    std::string error;
    CHECK(session->load(&error));
    CHECK(error.empty());
    root->layout_children();
    model.after_write = [&] { session.reset(); };
    root->simulate_click({150, 100});
    CHECK(session == nullptr);
    CHECK(model.writes >= 1);
}

// The view tree of an editor, counting how many are alive.
int g_open_roots = 0;
class CountedRoot final : public view::View {
public:
    CountedRoot() { ++g_open_roots; }
    ~CountedRoot() override { --g_open_roots; }
};

// An editor in a window whose DAW may close it from inside any callback. The
// window owns the frame clock and goes at once; the script and the views go as
// an embedding hands them over.
// Each handler goes on after its first write, where the DAW closes the editor.
constexpr const char* kEditingScript = R"JS(
createCol('page', ''); setFlex('page', 'flex_grow', 1); layout();
function edit() { setParam('cutoff', 1); setParam('cutoff', 0.25); createLabel('late', 'x', 'page'); }
on('page', 'pointerdown', edit);
on('document', 'keydown', edit);
onParamChanged('wave', function (p) { if (p.value === 1) edit(); if (p.value === 2) setTimeout(edit, 1); });
)JS";
// Edits while it is being loaded.
constexpr const char* kLoadingScript = R"JS(
createCol('page', '');
setParam('cutoff', 0.25); setParam('wave', 1); createLabel('late', 'x', 'page'); layout();
)JS";

struct ClosableEditor {
    explicit ClosableEditor(value::ParamModel& params, std::string source = kEditingScript)
        : model(params), script(std::move(source)) {}
    ~ClosableEditor() { close(); }

    void create() {
        root = std::make_unique<CountedRoot>();
        root->set_bounds({0, 0, 300, 200});
        clock = std::make_unique<view::FrameClock>();
        root->set_frame_clock(clock.get());
        session = std::make_unique<view::ScriptedUiSession>(*root, model, options_for(script));
    }
    void open() {
        create();
        std::string error;
        CHECK(session->load(&error));
        CHECK(error.empty());
        root->layout_children();
        frame();
    }
    void close() {
        if (!session) return;
        root->set_frame_clock(nullptr);
        clock.reset();
        session->release_root();
        view::EditorCallScope::release(std::move(session));
        view::EditorCallScope::release(std::move(root));
    }
    // What a plug-in window does for a press and for a refresh.
    void press() {
        const view::EditorCallScope call;
        root->simulate_click({150, 100});
    }
    void frame() {
        const view::EditorCallScope call;
        if (session) session->poll();
        if (!clock) return;
        now += 1.0 / 60.0;
        const auto tick = view::begin_host_frame(root.get(), *clock, pump, now, true);
        if (!tick.closed) view::advance_host_frame(root.get(), *clock, tick.dt);
    }

    value::ParamModel& model;
    std::string script;
    std::unique_ptr<view::FrameClock> clock;
    std::unique_ptr<view::View> root;
    std::unique_ptr<view::ScriptedUiSession> session;
    view::HostFramePump pump;
    double now = 1.0;
};

enum class Then { nothing, reopen, reopen_and_close };

// Opens an editor, closes it from inside the call that `run` makes into it, and
// checks what is left when that call has returned.
template <typename Arm, typename Run> void close_inside(Then then, Arm&& arm, Run&& run) {
    auto inner = make_model();
    ReentrantModel model(inner);
    ClosableEditor editor(model);
    editor.open();
    CHECK(g_open_roots == 1);
    bool closed = false;
    int kept = 0;
    arm(editor, model, [&] {
        if (std::exchange(closed, true)) return;
        editor.close();
        if (then != Then::nothing) editor.open();
        if (then == Then::reopen_and_close) editor.close();
        kept = g_open_roots;
    });
    run(editor, model);
    CHECK(closed);
    // Freed only once the call had returned, and then all of it.
    CHECK(kept == (then == Then::nothing ? 1 : 2));
    CHECK(g_open_roots == (then == Then::reopen ? 1 : 0));
    // The rest of the handler no longer reached the model, and an editor opened
    // inside it did not get the same key.
    CHECK(model.writes <= 1);
    if (then == Then::reopen) {
        model.after_write = {};
        const int before = model.writes;
        editor.press();
        CHECK(model.writes == before + 2);
    }
    editor.close();
    CHECK(g_open_roots == 0);
}

constexpr Then kThen[] = {Then::nothing, Then::reopen, Then::reopen_and_close};

FRAMEWORK_TEST(a_script_handler_can_close_its_own_editor) {
    const auto on_write = [](ClosableEditor&, ReentrantModel& model, std::function<void()> close) {
        model.after_write = std::move(close);
    };
    for (const Then then : kThen) {
        close_inside(then, on_write, [](ClosableEditor& e, ReentrantModel&) { e.press(); });
        // From a parameter's change callback, which the frame delivers.
        close_inside(then, on_write, [](ClosableEditor& e, ReentrantModel& model) {
            model.CountingModel::set_normalized(model.resolve("wave"), 1.0 / 3.0);
            model.writes = 0;
            e.frame();
        });
        // From a timer. A later frame runs it, or this one if it is slow.
        close_inside(then, on_write, [](ClosableEditor& e, ReentrantModel& model) {
            model.CountingModel::set_normalized(model.resolve("wave"), 2.0 / 3.0);
            model.writes = 0;
            e.frame();
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            e.frame();
        });
        // From a key, which every live script gets.
        close_inside(then, on_write, [](ClosableEditor&, ReentrantModel&) {
            view::script_events::dispatch_global_key('a', 0, true);
        });
        close_inside(then, on_write, [](ClosableEditor& e, ReentrantModel&) {
            view::script_events::dispatch_key_for_root(*e.root, 'a', 0, true);
        });
        close_inside(then, on_write, [](ClosableEditor&, ReentrantModel&) {
            view::WidgetBridge::dispatch_document_event("keydown", "{}");
        });
    }
}

// The DAW closes the editor on the first write of the script that `run` loads.
template <typename Run> void close_while_loading(Then then, bool reload, Run&& run) {
    auto inner = make_model();
    ReentrantModel model(inner);
    ClosableEditor editor(model, kLoadingScript);
    if (reload) editor.open(); else editor.create();
    model.writes = 0;
    bool closed = false;
    int kept = 0;
    model.after_write = [&] {
        closed = true;
        editor.close();
        if (then != Then::nothing) editor.open();
        if (then == Then::reopen_and_close) editor.close();
        kept = g_open_roots;
    };
    CHECK(!run(*editor.session));
    CHECK(closed);
    CHECK(kept == (then == Then::nothing ? 1 : 2));
    CHECK(g_open_roots == (then == Then::reopen ? 1 : 0));
    // One write, and the two of the editor that was opened inside it.
    CHECK(model.writes == (then == Then::nothing ? 1 : 3));
    editor.close();
    CHECK(g_open_roots == 0);
}

FRAMEWORK_TEST(a_script_can_close_its_own_editor_while_it_loads) {
    for (const Then then : kThen) {
        std::string error;
        close_while_loading(then, false, [&](view::ScriptedUiSession& s) { return s.load(&error); });
        CHECK(!error.empty());
        close_while_loading(then, false, [](view::ScriptedUiSession& s) {
            const view::ScopedDeferredDocumentLoad hosted;
            CHECK(s.load_deferrable());
            return s.complete_pending_load();
        });
        // The first frame shows the empty editor, the second loads.
        close_while_loading(then, false, [](view::ScriptedUiSession& s) {
            {
                const view::ScopedDeferredDocumentLoad hosted;
                CHECK(s.load_deferrable());
            }
            CHECK(s.poll());
            return s.poll();
        });
    }
}

FRAMEWORK_TEST(a_reload_can_close_the_editor_when_its_writes_are_delivered) {
    for (const Then then : kThen) {
        std::string error;
        close_while_loading(then, true, [&](view::ScriptedUiSession& s) { return s.reload(&error); });
        CHECK(!error.empty());
        // As poll() does it, inside a call that is already open. The file watcher
        // that makes poll() reload is not run here.
        close_while_loading(then, true, [](view::ScriptedUiSession& s) {
            const view::EditorCallScope call;
            return s.reload();
        });
    }
}

// The host closes in the first begin, or in the first write.
void cut_off_an_acceptance(bool in_begin) {
    auto inner = make_model();
    ReentrantModel model(inner);
    auto staged = view::stage_params(model);
    int heard = 0;
    auto subscription = staged->subscribe([&](auto, double) { ++heard; });
    const auto cutoff = staged->resolve("cutoff");
    const auto wave = staged->resolve("wave");
    staged->begin(cutoff);
    staged->set_normalized(cutoff, 1.0);
    staged->end(cutoff);
    staged->begin(wave);
    staged->set_normalized(wave, 1.0);
    staged->end(wave);
    heard = 0;
    int ends_when_closed = 0;
    (in_begin ? model.after_begin : model.after_write) = [&] {
        staged->cut_off();
        ends_when_closed = model.ends;
    };
    staged->accept();
    CHECK(ends_when_closed == 1);
    CHECK(model.begins == 1 && model.writes == (in_begin ? 0 : 1) && model.ends == 1);
    CHECK(heard == 0);
}

FRAMEWORK_TEST(a_cut_off_acceptance_ends_the_gesture_it_opened) {
    cut_off_an_acceptance(true);
    cut_off_an_acceptance(false);
}

FRAMEWORK_TEST(a_script_handler_can_destroy_its_own_session) {
    auto inner = make_model();
    ReentrantModel model(inner);
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    auto session = std::make_unique<view::ScriptedUiSession>(root, model, options_for(
        "createCol('page', ''); setFlex('page', 'flex_grow', 1); layout();"
        "on('page', 'pointerdown', function () {"
        "  setParam('cutoff', 1); setParam('cutoff', 0.25); layout(); });"));
    std::string error;
    CHECK(session->load(&error));
    CHECK(error.empty());
    root.layout_children();
    model.after_write = [&] { session.reset(); };
    root.simulate_click({150, 100});
    CHECK(session == nullptr);
    CHECK(model.writes == 1);
}

class DelayedModel final : public CountingModel {
public:
    using CountingModel::CountingModel;
    value::Subscription subscribe(Listener listener) override {
        auto slot = std::make_shared<Listener>(std::move(listener));
        listeners.push_back(slot);
        return value::Subscription([slot] { *slot = {}; });
    }
    void set_normalized(value::ParamHandle p, double n) override {
        const auto before = normalized(p);
        CountingModel::set_normalized(p, n);
        const auto after = normalized(p);
        if (before == after) return;
        for (auto listener : listeners)
            pending.push_back([listener, p, after] { if (*listener) (*listener)(p, after); });
    }
    void flush() {
        auto batch = std::exchange(pending, {});
        for (auto& notify : batch) notify();
    }
    std::vector<std::shared_ptr<Listener>> listeners;
    std::vector<std::function<void()>> pending;
};

FRAMEWORK_TEST(delayed_acceptance_delivers_once_per_subscription_and_keeps_external_changes) {
    auto inner = make_model();
    DelayedModel model(inner);
    auto staged = view::stage_params(model);
    auto wave = staged->resolve("wave");
    std::vector<double> early, late;
    auto first = staged->subscribe([&](auto, double n) { early.push_back(n); });
    staged->set_normalized(wave, 1.0 / 3.0);
    staged->set_normalized(wave, 2.0 / 3.0);
    auto second = staged->subscribe([&](auto, double n) { late.push_back(n); });
    CHECK(staged->accept());
    model.flush();
    CHECK(early.size() == 2);
    CHECK(late.size() == 1 && approx_equal(late.back(), 2.0 / 3.0));
    model.set_normalized(wave, 1.0);
    model.flush();
    CHECK(early.size() == 3 && late.size() == 2);
    // A rejected candidate's queued notifications must not escape destruction.
    int rejected_deliveries = 0;
    value::Subscription retained;
    {
        auto rejected = view::stage_params(model);
        retained = rejected->subscribe([&](auto, double) { ++rejected_deliveries; });
        rejected->set_normalized(wave, 0.0);
        model.set_normalized(wave, 1.0 / 3.0);
    }
    model.flush();
    CHECK(early.size() == 4 && late.size() == 3);
    CHECK(rejected_deliveries == 1);
}

FRAMEWORK_TEST(store_preview_matches_skew_and_plain_domain_steps_without_writing) {
    vellum::state::StateStore store;
    store.add_parameter({.id = 7, .name = "Curve", .range = {0.0f, 10.0f, 0.0f, 2.0f, 0.5f}});
    vellum::state::ParamInfo integer;
    integer.id = 8;
    integer.name = "Integer";
    integer.range = {-10.0f, 10.0f, 0.0f, 2.0f, 0.5f, true};
    integer.kind = vellum::state::ParamKind::Integer;
    store.add_parameter(integer);
    view::StateStoreParamModel source(store);
    for (auto key : {"Curve", "Integer"}) {
        auto p = source.resolve(key);
        for (double n : {0.13, 0.37, 0.61, 0.89}) {
            auto staged = view::stage_params(source);
            const auto before = source.normalized(p);
            staged->set_normalized(p, n);
            const auto preview = staged->normalized(p);
            CHECK(source.normalized(p) == before);
            CHECK(staged->accept());
            CHECK(approx_equal(preview, source.normalized(p)));
        }
        const auto before = source.normalized(p);
        { auto rejected = view::stage_params(source); rejected->set_normalized(p, 0.01); }
        CHECK(source.normalized(p) == before);
    }
}

FRAMEWORK_TEST(staged_plain_writes_require_an_exact_preview_contract) {
    auto model = make_model();
    auto staged = view::stage_params(model);
    const auto wave = staged->resolve("wave");
    bool rejected = false;
    try { value::metadata_of(*staged)->set_plain_value(wave, 2.0); }
    catch (const std::runtime_error&) { rejected = true; }
    CHECK(rejected);
    CHECK(staged->error().find("ParamMetadata::set_plain_value") != std::string::npos);
    CHECK(approx_equal(model.normalized(wave), 0.0));
}

FRAMEWORK_TEST(a_model_session_runs_its_script_against_the_model) {
    auto inner = make_model();
    CountingModel model(inner);
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiSession session(
        root, model, options_for("createKnob('cutoff', 0, 0, 40, 40); setParam('cutoff', 0.75);"));
    std::string error;
    CHECK(session.load(&error));
    CHECK(error.empty());
    CHECK(approx_equal(inner.normalized(inner.resolve("cutoff")), 0.75));
    CHECK(model.writes == 1);
    CHECK(session.bridge() != nullptr);
    CHECK(&session.bridge()->params() == &model);
}

FRAMEWORK_TEST(a_model_session_reload_publishes_one_write) {
    auto inner = make_model();
    CountingModel model(inner);
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiSession session(
        root, model, options_for("createKnob('cutoff', 0, 0, 40, 40); setParam('cutoff', 0.75);"));
    std::string error;
    CHECK(session.load(&error));
    CHECK(model.writes == 1);

    const auto probes = session.probe_realm_evaluations();
    CHECK(session.probe_dropped_writes() == 0);
    CHECK(session.reload(&error));
    CHECK(error.empty());
    // Ordinary reload evaluates once with a local parameter overlay.
    CHECK(session.probe_realm_evaluations() == probes);
    CHECK(session.probe_dropped_writes() == 0);
    CHECK(model.writes == 2);
    CHECK(&session.bridge()->params() == &model);
}

FRAMEWORK_TEST(reload_reads_candidate_writes_and_rejects_without_host_actions) {
    auto inner = make_model();
    CountingModel model(inner);
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    bool reject = true;
    int actions = 0;
    view::ScriptedUiSession session(root, model, options_for(
        "createKnob('cutoff', 0, 0, 40, 40);"
        "if (typeof hostState === 'function') {"
        "  setParam('cutoff', 0.75);"
        "  if (getRootSize().width !== 300 || getParam('cutoff') !== 0.75)"
        "    throw Error('candidate reads differ');"
        "  if (JSON.parse(hostState('{}')).reject) throw Error('candidate rejected');"
        "}"));
    std::string error;
    CHECK(session.load(&error));
    auto* old = session.bridge();
    auto* old_knob = old->widget("cutoff");
    session.attach_native_message_handler("hostState",
        [&](std::string_view) { ++actions; return std::string("{}"); },
        [&](std::string_view) { return std::string(reject ? "{\"reject\":true}" : "{\"reject\":false}"); });
    CHECK(!session.reload(&error));
    CHECK(error.find("candidate rejected") != std::string::npos);
    CHECK(model.writes == 0 && actions == 0);
    CHECK(approx_equal(inner.normalized(inner.resolve("cutoff")), 0.5));
    CHECK(session.bridge() == old && old->widget("cutoff") == old_knob);
    reject = false;
    CHECK(session.reload(&error));
    CHECK(model.writes == 1 && actions == 0);
    CHECK(approx_equal(inner.normalized(inner.resolve("cutoff")), 0.75));
    session.bridge()->load_script("hostState('{}')");
    CHECK(actions == 1);
    session.bridge()->load_script("setParam('cutoff', 0.25)");
    CHECK(model.writes == 2);

    // No request-name inference: even a harmless-looking envelope is denied
    // unless the endpoint owner supplies the read-only contract.
    session.attach_native_message_handler("hostState", [&](std::string_view) {
        ++actions;
        return std::string("{}");
    });
    old = session.bridge();
    CHECK(!session.reload(&error));
    CHECK(error.find("read-only validation query") != std::string::npos);
    CHECK(model.writes == 2 && actions == 1);
    CHECK(session.bridge() == old);
}

FRAMEWORK_TEST(a_store_session_is_unchanged) {
    vellum::state::StateStore store;
    store.add_parameter({.id = 3, .name = "Gain", .range = {0.0f, 1.0f, 0.5f}});
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiSession session(root, store, options_for("setParam('Gain', 0.25);"));
    std::string error;
    CHECK(session.load(&error));
    CHECK(std::abs(store.get_normalized(3) - 0.25f) < 1e-6f);
    CHECK(session.reload(&error));
    CHECK(std::abs(store.get_normalized(3) - 0.25f) < 1e-6f);
    CHECK(session.probe_dropped_writes() == 0);
    CHECK(session.bridge() != nullptr);
    CHECK(value::metadata_of(session.bridge()->params()) != nullptr);
}

FRAMEWORK_TEST(empty_capability_session_applies_captured_knob_indicator) {
    auto model = make_model();
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiSession session(
        root, model, empty_capability_options(
            "createKnob('cutoff', 0, 0, 40, 40);"
            "setKnobCapturedIndicator('cutoff', 0.2, 0.8, 2.5, '#12abef', 0.35);"));
    std::string error;
    CHECK(session.load(&error));
    CHECK(error.empty());
    auto* knob = dynamic_cast<view::Knob*>(session.bridge()->widget("cutoff"));
    CHECK(knob != nullptr);
    CHECK(knob->has_captured_indicator());
    CHECK(std::abs(knob->captured_indicator_r_in() - 0.2f) < 1e-6f);
    CHECK(std::abs(knob->captured_indicator_r_out() - 0.8f) < 1e-6f);
    CHECK(std::abs(knob->captured_indicator_phase_rad() - 0.35f) < 1e-6f);
}

FRAMEWORK_TEST(empty_capability_session_hides_file_reading_asset_api) {
    auto model = make_model();
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiSession session(
        root, model, empty_capability_options(
            "if (typeof setImageSource !== 'undefined') throw new Error('filesystem API granted');"
            "if (typeof setKnobSpriteStrip !== 'undefined') throw new Error('filesystem API granted');"
            "if (typeof setFaderCapturedArt !== 'undefined') throw new Error('filesystem API granted');"));
    std::string error;
    CHECK(session.load(&error));
    CHECK(error.empty());
}

// Builds a DesignIR whose nodes carry every captured-asset attribute the
// generator turns into a file-reading call.
vellum::view::DesignIR captured_asset_design() {
    using vellum::view::AudioWidgetType;
    using vellum::view::IRNode;
    vellum::view::DesignIR ir;
    ir.root.type = "frame";
    ir.root.name = "root";

    IRNode image;
    image.type = "image";
    image.name = "art";
    image.attributes["asset_path"] = "/assets/art.png";

    IRNode knob;
    knob.type = "frame";
    knob.name = "cutoff";
    knob.audio_widget = AudioWidgetType::knob;
    knob.attributes["asset_path"] = "/assets/knob.png";

    IRNode fader;
    fader.type = "frame";
    fader.name = "level";
    fader.audio_widget = AudioWidgetType::fader;
    fader.attributes["fader_body_asset_path"] = "/assets/body.png";
    fader.attributes["fader_indicator_asset_path"] = "/assets/indicator.png";

    ir.root.children = {image, knob, fader};
    return ir;
}

FRAMEWORK_TEST(generated_captured_asset_calls_are_guarded_for_empty_capability) {
    auto model = make_model();
    view::View root;
    root.set_bounds({0, 0, 300, 200});

    for (const auto mode : {view::CodeGenMode::bridge_native_js, view::CodeGenMode::web_compat}) {
        view::CodeGenOptions codegen;
        codegen.mode = mode;
        codegen.use_silver_knobs = false;
        const std::string js = view::generate_pulp_js(captured_asset_design(), codegen);

        // Every file-reading call the generator emits for captured assets
        // sits behind a typeof guard.
        const bool native = mode == view::CodeGenMode::bridge_native_js;
        CHECK(js.find("typeof setFaderCapturedArt === 'function'") != std::string::npos);
        if (native) {
            CHECK(js.find("typeof setImageSource === 'function'") != std::string::npos);
            CHECK(js.find("typeof setKnobSpriteStrip === 'function'") != std::string::npos);
        }

        // The generated script loads with the filesystem APIs absent.
        view::ScriptedUiSession session(root, model, empty_capability_options(js));
        std::string error;
        CHECK(session.load(&error));
        CHECK(error.empty());
    }
}

// A script that refuses to run unless getParamMetadata reports what the live
// realm reports for a model with (`with`) or without ParamMetadata. A reload
// runs it first in the probe, so a probe that saw different metadata would
// throw there and fail the reload.
std::string metadata_check_script(bool with_metadata) {
    std::string script =
        "const m = getParamMetadata('wave');"
        "if (m.labels.join(',') !== 'sine,tri,saw,square') throw new Error('labels ' + m.labels);";
    script += with_metadata
                  ? "if (m.skew !== 1 || m.step !== 1) throw new Error('metadata missing');"
                  : "if (m.skew !== undefined || m.step !== undefined) throw new Error('invented metadata');";
    return script;
}

FRAMEWORK_TEST(the_probe_sees_the_live_metadata_of_a_model_without_it) {
    auto inner = make_model();
    CountingModel model(inner);  // forwards, and provides no ParamMetadata
    CHECK(value::metadata_of(model) == nullptr);
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiSession session(root, model, options_for(metadata_check_script(false)));
    std::string error;
    CHECK(session.load(&error));
    CHECK(error.empty());
    CHECK(session.reload(&error));
    CHECK(error.empty());
}

FRAMEWORK_TEST(the_probe_sees_the_live_metadata_of_a_model_with_it) {
    auto model = make_model();
    view::View root;
    root.set_bounds({0, 0, 300, 200});
    view::ScriptedUiSession session(root, model, options_for(metadata_check_script(true)));
    std::string error;
    CHECK(session.load(&error));
    CHECK(error.empty());
    CHECK(session.reload(&error));
    CHECK(error.empty());
}

FRAMEWORK_TEST(a_frame_callback_can_close_the_editor) {
    const auto run = [](ClosableEditor& e, ReentrantModel&) { e.frame(); };
    for (const Then then : kThen) {
        close_inside(then, [](ClosableEditor& e, ReentrantModel&, std::function<void()> close) {
            e.clock->subscribe([close = std::move(close)](float) { close(); return true; });
            e.clock->subscribe([](float) { return true; });
        }, run);
        close_inside(then, [](ClosableEditor& e, ReentrantModel&, std::function<void()> close) {
            e.clock->subscribe_activity([close = std::move(close)](float) { close(); });
            e.clock->subscribe_activity([](float) {});
        }, run);
    }
}

FRAMEWORK_TEST(a_clock_destroyed_by_its_own_callback_stops_the_frame) {
    // A callback that keeps nothing: the clock is destroyed as it runs.
    int later = 0;
    view::View root;
    view::HostFramePump pump;
    auto clock = std::make_unique<view::FrameClock>();
    clock->subscribe([&](float) { clock.reset(); return true; });
    clock->subscribe([&](float) { ++later; return true; });
    CHECK(!view::advance_host_frame(&root, *clock, 0.016f));
    clock = std::make_unique<view::FrameClock>();
    clock->subscribe_activity([&](float) { clock.reset(); });
    clock->subscribe_activity([&](float) { ++later; });
    CHECK(view::begin_host_frame(&root, *clock, pump, 1.0, true).closed);
    CHECK(later == 0);
}

}  // namespace

int main() { return framework_test::run_all(); }
