#pragma once

/// @file parameter_binding.hpp
/// Two-way binding between a standard widget and a store parameter, with
/// host automation gestures. One call replaces the hand-written
/// widget-callback ↔ parameter-listener pair an editor would otherwise
/// maintain per control.
///
/// `bind_parameter(widget, store, id)` wires, with no further code:
///   - widget interaction → host gesture (begin on press, end on release; a
///     discrete control -- toggle, button, combo, stepper -- is one complete
///     gesture per change) so DAWs record the control's automation;
///   - widget value changes → `store.set_normalized(id, …)`;
///   - store changes (automation playback, preset load) → the widget's
///     displayed value, so the control moves while the host plays it back;
///   - for a continuous control (Knob, Fader, RangeSlider, XYPad), the
///     parameter's modulated value as the control's one indicator: a host's
///     CLAP modulation by default, and the plugin's own modulation when it
///     publishes one (StateStore::set_display_modulation). Nothing changes
///     when nothing modulates the parameter. Modulation never writes a host
///     lane. A discrete control (toggle, button, checkbox, combo, stepper)
///     shows its base: a stepped parameter has no position between states
///     for a modulator to move it to.
///
/// Bind once, get automation and playback animation for free. Showing a
/// plugin's INTERNAL modulation is opt-in (the plugin publishes it); any
/// modulation menus or routing UI are the plugin's own.
///
/// It returns a `ParameterBinding` that owns the store listener. The binding
/// is lifetime-scoped: keep it alive for as long as the widget is bound
/// (typically as a member of the editor, so it dies with the widget).
/// Dropping it stops parameter changes from reaching the widget; the widget's
/// own callbacks stay installed and keep writing the store, with balanced
/// gestures, until the widget replaces them or is destroyed.
///
/// Without this, a widget changes the parameter audibly but the host does
/// not record the move, because the raw value write is not bracketed in a
/// gesture. See vellum::state::ParameterEdit for the lower-level primitive
/// used by bespoke (non-widget) controls.
///
/// `bind_parameter(widget, model, handle)` binds the same widget to a
/// `vellum::value::ParamModel` instead of a store. It keeps the same contract:
/// widget gestures are the model's nested `begin()`/`end()`, widget values are
/// `set_normalized()`, and every model change moves the widget without
/// reporting an edit back. A model is polled for modulation, never watched, so
/// a continuous control shows its modulated value when the editor calls
/// `ParameterBinding::tick()` at its UI tick. A store binding needs no tick;
/// calling it there does nothing.
///
/// UI-thread only.

#include <algorithm>
#include <cmath>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>
#include <vellum/state/param_json.hpp>
#include <vellum/state/parameter.hpp>
#include <vellum/state/store.hpp>
#include <vellum/view/design_frame_view.hpp> // DesignStepper
#include <vellum/view/ui_components.hpp>     // ComboBox
#include <vellum/view/widgets.hpp>
#include <vellum/value/param_metadata.hpp>
#include <vellum/value/param_model.hpp>
#include <utility>

namespace vellum::view {

/// RAII owner of a widget↔parameter binding's store listener. Move-only;
/// keep it alive for the binding's lifetime.
class ParameterBinding {
public:
    ParameterBinding() = default;
    explicit ParameterBinding(state::ListenerToken token) : token_(std::move(token)) {}
    ParameterBinding(state::ListenerToken token, state::StateStore::ModulationWatch watch)
        : token_(std::move(token)), watch_(std::move(watch)) {}
    /// A two-parameter control (XY pad): one watch per axis.
    ParameterBinding(state::ListenerToken token, state::StateStore::ModulationWatch watch,
                     state::StateStore::ModulationWatch second_watch)
        : token_(std::move(token)), watch_(std::move(watch)),
          second_watch_(std::move(second_watch)) {}
    /// A binding to a `value::ParamModel`: the model subscription, and the
    /// modulation poll `tick()` runs (empty for a control that shows none).
    ParameterBinding(value::Subscription subscription, std::function<void()> poll)
        : subscription_(std::move(subscription)), poll_(std::move(poll)) {}
    ParameterBinding(ParameterBinding&&) noexcept = default;
    ParameterBinding& operator=(ParameterBinding&&) noexcept = default;
    ParameterBinding(const ParameterBinding&) = delete;
    ParameterBinding& operator=(const ParameterBinding&) = delete;

    /// Poll the bound model for modulation and update the control's modulated
    /// value. Call once per UI tick, before the control paints. Does nothing
    /// for a store binding, which the store's own pump services.
    void tick() {
        if (poll_)
            poll_();
    }

    /// Turn a model binding made over `model` into a store binding: the
    /// binding keeps `model` alive, and the store's modulation watches replace
    /// the model poll, so the store's pump shows modulation and `tick()` does
    /// nothing.
    [[nodiscard]] ParameterBinding with_store_display(std::shared_ptr<value::ParamModel> model,
                                                      state::StateStore::ModulationWatch watch,
                                                      state::StateStore::ModulationWatch second_watch = {}) && {
        model_ = std::move(model);
        watch_ = std::move(watch);
        second_watch_ = std::move(second_watch);
        poll_ = {};
        return std::move(*this);
    }

private:
    state::ListenerToken token_;
    state::StateStore::ModulationWatch watch_;
    state::StateStore::ModulationWatch second_watch_;
    // Declared before the subscription, so the subscription is removed while
    // the model it was registered with is still alive.
    std::shared_ptr<value::ParamModel> model_;
    value::Subscription subscription_;
    std::function<void()> poll_;
};

/// A `value::ParamModel` over a `state::StateStore`, so a store binding takes
/// the same path as a model binding. A parameter's key is its name, and
/// `handle()` names one by id. Values map through the parameter's own
/// `ParamRange`; gestures are the store's `begin_gesture()`/`end_gesture()`,
/// with only the outermost of nested ones forwarded; listeners are registered
/// to replay on a state restore (`ListenerRestoreBehavior::Reconcile`); and the
/// modulated value is the store's `displayed_modulation()`. As
/// `value::ParamMetadata` it reports each parameter's `ParamRange` and value
/// labels, and its plain value is the store's own `get_value()`/`set_value()`.
/// UI thread only.
class StateStoreParamModel final : public value::ParamModel, public value::ParamMetadata,
                                   public value::ParamWritePreview {
public:
    explicit StateStoreParamModel(state::StateStore& store, bool lease_gestures = false)
        : store_(store), lease_gestures_(lease_gestures) {}
    StateStoreParamModel(const StateStoreParamModel&) = delete;
    StateStoreParamModel& operator=(const StateStoreParamModel&) = delete;

    /// The handle of parameter `id`, or an invalid handle when the store has
    /// no such parameter.
    [[nodiscard]] value::ParamHandle handle(state::ParamID id) const {
        return store_.info(id) ? value::ParamHandle{static_cast<std::uint32_t>(id), this}
                               : value::ParamHandle{};
    }

    [[nodiscard]] value::ParamHandle resolve(std::string_view key) override {
        for (const auto& info : store_.all_params())
            if (info.name == key)
                return handle(info.id);
        return {};
    }

    [[nodiscard]] double normalized(value::ParamHandle param) override {
        const auto* info = find(param);
        return info ? store_.get_normalized(info->id) : 0.0;
    }

    void set_normalized(value::ParamHandle param, double normalized) override {
        const auto* info = find(param);
        if (!info || std::isnan(normalized))
            return;
        store_.set_normalized(info->id, static_cast<float>(std::clamp(normalized, 0.0, 1.0)));
    }

    double preview_normalized(value::ParamHandle param, double n) override {
        const auto* info = find(param);
        if (!info || std::isnan(n)) return normalized(param);
        auto plain = info->range.denormalize(clamped(n));
        if (info->kind != state::ParamKind::Continuous)
            plain = state::constrain_param_value(*info, plain);
        return info->range.normalize(plain);
    }

    void begin(value::ParamHandle param) override {
        const auto* info = find(param);
        if (!info) return;
        const auto depth = gesture_depth_[info->id]++;
        if (lease_gestures_) store_.acquire_gesture(info->id);
        else if (depth == 0) store_.begin_gesture(info->id);
    }

    void end(value::ParamHandle param) override {
        const auto* info = find(param);
        if (!info)
            return;
        auto open = gesture_depth_.find(info->id);
        if (open == gesture_depth_.end() || open->second == 0)
            return;
        --open->second;
        if (lease_gestures_) store_.release_gesture(info->id);
        else if (open->second == 0) store_.end_gesture(info->id);
    }

    [[nodiscard]] std::string display_text(value::ParamHandle param, double normalized) override {
        const auto* info = find(param);
        return info ? state::param_display_text(*info, info->range.denormalize(clamped(normalized)))
                    : std::string{};
    }

    [[nodiscard]] int value_count(value::ParamHandle param) override {
        const auto* info = find(param);
        return info ? count_of(*info) : 0;
    }

    [[nodiscard]] value::Subscription subscribe(Listener listener) override {
        if (!listener)
            return {};
        auto token = std::make_shared<state::ListenerToken>(store_.add_listener(
            [this, listener = std::move(listener)](state::ParamID changed, float) {
                listener(handle(changed), store_.get_normalized(changed));
            },
            state::ListenerThread::Main, state::ListenerRestoreBehavior::Reconcile));
        return value::Subscription([token] { token->reset(); });
    }

    [[nodiscard]] value::ParamInfo info(value::ParamHandle param) override {
        const auto* info = find(param);
        if (!info)
            return {};
        return {info->name, info->unit, info->range.normalize(info->range.default_value),
                count_of(*info)};
    }

    [[nodiscard]] double plain(value::ParamHandle param, double normalized) override {
        const auto* info = find(param);
        return info && !std::isnan(normalized) ? info->range.denormalize(clamped(normalized)) : 0.0;
    }

    [[nodiscard]] double normalized_from_plain(value::ParamHandle param, double plain) override {
        const auto* info = find(param);
        return info && !std::isnan(plain) ? info->range.normalize(static_cast<float>(plain)) : 0.0;
    }

    [[nodiscard]] std::optional<double> parse_text(value::ParamHandle param,
                                                   std::string_view text) override {
        const auto* info = find(param);
        float parsed = 0.0f;
        if (!info || !state::param_parse_display_text(*info, std::string(text), parsed))
            return std::nullopt;
        return info->range.normalize(parsed);
    }

    [[nodiscard]] std::optional<double> modulated_normalized(value::ParamHandle param) override {
        const auto* info = find(param);
        if (!info)
            return std::nullopt;
        if (const auto played = store_.displayed_modulation(info->id))
            return *played;
        return std::nullopt;
    }

    [[nodiscard]] value::ParamRange range(value::ParamHandle param) override {
        const auto* info = find(param);
        if (!info)
            return {};
        // The store quantizes in plain units after the curve, so its values
        // are evenly spaced at `step` and `plain_values` stays empty.
        value::ParamRange r;
        r.plain_min = info->range.min;
        r.plain_max = info->range.max;
        r.plain_default = info->range.default_value;
        r.step = info->range.step;
        r.skew = info->range.skew;
        r.symmetric_skew = info->range.symmetric_skew;
        return r;
    }

    [[nodiscard]] std::vector<std::string> value_labels(value::ParamHandle param) override {
        const auto* info = find(param);
        return info ? info->value_labels : std::vector<std::string>{};
    }

    [[nodiscard]] double plain_value(value::ParamHandle param) override {
        const auto* info = find(param);
        return info ? store_.get_value(info->id) : 0.0;
    }

    void set_plain_value(value::ParamHandle param, double plain) override {
        const auto* info = find(param);
        if (info && !std::isnan(plain))
            store_.set_value(info->id, static_cast<float>(plain));
    }

private:
    const state::ParamInfo* find(value::ParamHandle param) const {
        return param.valid() && param.owner == this
                   ? store_.info(static_cast<state::ParamID>(param.id))
                   : nullptr;
    }
    static float clamped(double normalized) {
        return static_cast<float>(std::clamp(normalized, 0.0, 1.0));
    }
    static int count_of(const state::ParamInfo& info) {
        const float span = info.range.max - info.range.min;
        if (info.range.step <= 0.0f || span <= 0.0f)
            return 0;
        return static_cast<int>(std::lround(span / info.range.step)) + 1;
    }

    state::StateStore& store_;
    // Bridge routes each own a lease, including overlapping candidate routes.
    bool lease_gestures_ = false;
    std::unordered_map<state::ParamID, int> gesture_depth_;
};

namespace detail {
/// The modulated-value half of a binding: whatever modulates the parameter
/// -- a host's CLAP modulation, or the plugin's own published modulation
/// (StateStore::set_display_modulation) -- is drawn on the control as its
/// played value; nothing is drawn when nothing modulates it. Serviced from
/// StateStore::pump_listeners() (the editor's UI tick), so it costs a few
/// relaxed loads per frame and a bounded repaint only when the value moves.
template <typename Control>
state::StateStore::ModulationWatch
watch_modulated_display(Control& control, state::StateStore& store, state::ParamID id) {
    return store.watch_modulation(id, [&control](std::optional<float> played) {
        if (played)
            control.set_modulated_value(*played);
        else
            control.clear_modulated_value();
    });
}

/// The modulated-value half of a model binding: reads
/// `ParamModel::modulated_normalized()` and draws it on the control, or clears
/// the indicator when nothing modulates the parameter.
template <typename Control>
std::function<void()> poll_modulated_display(Control& control, value::ParamModel& model,
                                             value::ParamHandle param) {
    if (!param.valid())
        return {};
    return [&control, &model, param] {
        if (const auto played = model.modulated_normalized(param))
            control.set_modulated_value(static_cast<float>(*played));
        else
            control.clear_modulated_value();
    };
}
} // namespace detail

/// Knob ↔ model parameter (normalized). A drag is one model gesture; a model
/// change moves the knob silently.
[[nodiscard]] inline ParameterBinding
bind_parameter(Knob& knob, value::ParamModel& model, value::ParamHandle param) {
    knob.set_value(static_cast<float>(model.normalized(param)));
    knob.on_gesture_begin = [&model, param] { model.begin(param); };
    knob.on_change = [&model, param](float v) { model.set_normalized(param, v); };
    knob.on_gesture_end = [&model, param] { model.end(param); };
    return ParameterBinding(value::watch(model, param,
                                         [&knob](double normalized) {
                                             knob.set_value(static_cast<float>(normalized));
                                         }),
                            detail::poll_modulated_display(knob, model, param));
}

namespace detail {
/// A continuous control bound to a model: a drag is one model gesture, the
/// control's values are `set_normalized()`, and `show` moves the control
/// silently for every model change.
template <typename Control, typename Show>
ParameterBinding bind_continuous(Control& control, value::ParamModel& model,
                                 value::ParamHandle param, Show show) {
    show(model.normalized(param));
    control.on_gesture_begin = [&model, param] { model.begin(param); };
    control.on_change = [&model, param](float v) { model.set_normalized(param, v); };
    control.on_gesture_end = [&model, param] { model.end(param); };
    return ParameterBinding(value::watch(model, param, std::move(show)),
                            poll_modulated_display(control, model, param));
}

/// One discrete edit as a complete gesture, so the host records it.
inline void write_one_shot(value::ParamModel& model, value::ParamHandle param,
                           double normalized) {
    model.begin(param);
    model.set_normalized(param, normalized);
    model.end(param);
}

/// The number of values an index control maps onto: the parameter's own
/// value count, or the control's option count when the parameter is
/// continuous or single-valued.
inline int index_value_count(value::ParamModel& model, value::ParamHandle param,
                             int option_count) {
    const int count = model.value_count(param);
    return count >= 2 ? count : option_count;
}

/// An index control (combo, stepper) bound to a model. A selection is a
/// one-shot gesture; a model change selects silently through `show`.
template <typename Show>
ParameterBinding bind_index(std::function<void(int)>& on_select, value::ParamModel& model,
                            value::ParamHandle param, int option_count, Show show) {
    const int count = index_value_count(model, param, option_count);
    show(value::normalized_to_value_index(model.normalized(param), count));
    on_select = [&model, param, count](int index) {
        write_one_shot(model, param, value::value_index_to_normalized(index, count));
    };
    return ParameterBinding(
        value::watch(model, param,
                     [show = std::move(show), count](double normalized) {
                         show(value::normalized_to_value_index(normalized, count));
                     }),
        {});
}

/// An on/off control bound to a model: on is 1, off is 0, and a value at or
/// above one half shows as on. A flip is a one-shot gesture.
template <typename Show>
ParameterBinding bind_switch(std::function<void(bool)>& on_flip, value::ParamModel& model,
                             value::ParamHandle param, Show show) {
    show(model.normalized(param) >= 0.5);
    on_flip = [&model, param](bool on) { write_one_shot(model, param, on ? 1.0 : 0.0); };
    return ParameterBinding(
        value::watch(model, param,
                     [show = std::move(show)](double normalized) { show(normalized >= 0.5); }),
        {});
}
} // namespace detail

/// Fader ↔ model parameter (normalized), as the knob.
[[nodiscard]] inline ParameterBinding
bind_parameter(Fader& fader, value::ParamModel& model, value::ParamHandle param) {
    return detail::bind_continuous(fader, model, param, [&fader](double normalized) {
        fader.set_value(static_cast<float>(normalized));
    });
}

/// Range slider ↔ model parameter (normalized), as the knob. A model change
/// moves the slider without notifying, so it never echoes back as an edit.
[[nodiscard]] inline ParameterBinding
bind_parameter(RangeSlider& slider, value::ParamModel& model, value::ParamHandle param) {
    return detail::bind_continuous(slider, model, param, [&slider](double normalized) {
        slider.set_value(static_cast<float>(normalized), Notify::none);
    });
}

/// XY pad ↔ two model parameters (normalized). A drag is one gesture on each
/// axis; each axis shows its own modulation at `tick()`.
[[nodiscard]] inline ParameterBinding
bind_parameter(XYPad& pad, value::ParamModel& model, value::ParamHandle x_param,
               value::ParamHandle y_param) {
    pad.set_x(static_cast<float>(model.normalized(x_param)));
    pad.set_y(static_cast<float>(model.normalized(y_param)));
    pad.on_gesture_begin = [&model, x_param, y_param] {
        model.begin(x_param);
        model.begin(y_param);
    };
    pad.on_change = [&model, x_param, y_param](float x, float y) {
        model.set_normalized(x_param, x);
        model.set_normalized(y_param, y);
    };
    pad.on_gesture_end = [&model, x_param, y_param] {
        model.end(x_param);
        model.end(y_param);
    };
    auto subscription = model.subscribe(
        [&pad, x_param, y_param](value::ParamHandle changed, double normalized) {
            if (x_param.valid() && changed == x_param)
                pad.set_x(static_cast<float>(normalized));
            if (y_param.valid() && changed == y_param)
                pad.set_y(static_cast<float>(normalized));
        });
    auto poll = [&pad, &model, x_param, y_param] {
        if (x_param.valid()) {
            if (const auto played = model.modulated_normalized(x_param))
                pad.set_modulated_x(static_cast<float>(*played));
            else
                pad.clear_modulated_x();
        }
        if (y_param.valid()) {
            if (const auto played = model.modulated_normalized(y_param))
                pad.set_modulated_y(static_cast<float>(*played));
            else
                pad.clear_modulated_y();
        }
    };
    return ParameterBinding(std::move(subscription), std::move(poll));
}

/// ComboBox ↔ model parameter. Item `i` is value index `i` of the
/// parameter's values (or of the combo's items when the parameter is
/// continuous). A selection is a one-shot gesture; a model change selects
/// silently.
[[nodiscard]] inline ParameterBinding
bind_parameter(ComboBox& combo, value::ParamModel& model, value::ParamHandle param) {
    return detail::bind_index(combo.on_change, model, param,
                              static_cast<int>(combo.items().size()),
                              [&combo](int index) { combo.set_selected_silent(index); });
}

/// DesignStepper ↔ model parameter, as the combo.
[[nodiscard]] inline ParameterBinding
bind_parameter(DesignStepper& stepper, value::ParamModel& model, value::ParamHandle param) {
    return detail::bind_index(stepper.on_select, model, param, stepper.option_count(),
                              [&stepper](int index) { stepper.set_selected_silent(index); });
}

/// Toggle (switch) ↔ model parameter, as a one-shot gesture per flip.
[[nodiscard]] inline ParameterBinding
bind_parameter(Toggle& toggle, value::ParamModel& model, value::ParamHandle param) {
    return detail::bind_switch(toggle.on_toggle, model, param,
                               [&toggle](bool on) { toggle.set_on(on); });
}

/// Checkbox ↔ model parameter, as a one-shot gesture per flip.
[[nodiscard]] inline ParameterBinding
bind_parameter(Checkbox& box, value::ParamModel& model, value::ParamHandle param) {
    return detail::bind_switch(box.on_change, model, param,
                               [&box](bool on) { box.set_checked(on); });
}

/// Toggle button ↔ model parameter, as a one-shot gesture per press.
[[nodiscard]] inline ParameterBinding
bind_parameter(ToggleButton& button, value::ParamModel& model, value::ParamHandle param) {
    return detail::bind_switch(button.on_toggle, model, param,
                               [&button](bool on) { button.set_on(on); });
}

namespace detail {
/// A store binding's widget callbacks outlive the binding: before the store
/// overloads went through a model they captured only the store, so a drag
/// after the binding was dropped still wrote it. Wrap `callback` so it also
/// owns `model`, the model it reaches; the model holds only the store, so
/// this keeps that behaviour and adds no ownership cycle.
template <typename Fn>
void keep_model_alive(std::function<Fn>& callback, std::shared_ptr<value::ParamModel> model) {
    if (!callback)
        return;
    callback = [f = std::move(callback), keep = std::move(model)](auto... args) {
        return f(args...);
    };
}

/// Every gesture and value callback a continuous control's model binding
/// installs.
template <typename Control>
void keep_model_alive_in_controls(Control& control, const std::shared_ptr<value::ParamModel>& model) {
    keep_model_alive(control.on_gesture_begin, model);
    keep_model_alive(control.on_change, model);
    keep_model_alive(control.on_gesture_end, model);
}
} // namespace detail

/// Knob ↔ parameter (normalized), through a `StateStoreParamModel`. The
/// store's pump shows modulation.
[[nodiscard]] inline ParameterBinding
bind_parameter(Knob& knob, state::StateStore& store, state::ParamID id) {
    auto model = std::make_shared<StateStoreParamModel>(store);
    auto binding = bind_parameter(knob, *model, model->handle(id));
    detail::keep_model_alive_in_controls(knob, model);
    return std::move(binding).with_store_display(model,
                                                 detail::watch_modulated_display(knob, store, id));
}

/// Fader ↔ parameter (normalized), as the knob.
[[nodiscard]] inline ParameterBinding
bind_parameter(Fader& fader, state::StateStore& store, state::ParamID id) {
    auto model = std::make_shared<StateStoreParamModel>(store);
    auto binding = bind_parameter(fader, *model, model->handle(id));
    detail::keep_model_alive_in_controls(fader, model);
    return std::move(binding).with_store_display(model,
                                                 detail::watch_modulated_display(fader, store, id));
}

/// XY pad ↔ two parameters (normalized). A single drag drives both.
[[nodiscard]] inline ParameterBinding
bind_parameter(XYPad& pad, state::StateStore& store, state::ParamID x_id, state::ParamID y_id) {
    auto model = std::make_shared<StateStoreParamModel>(store);
    auto binding = bind_parameter(pad, *model, model->handle(x_id), model->handle(y_id));
    detail::keep_model_alive_in_controls(pad, model);
    return std::move(binding).with_store_display(model,
                            store.watch_modulation(x_id,
                                                   [&pad](std::optional<float> played) {
                                                       if (played)
                                                           pad.set_modulated_x(*played);
                                                       else
                                                           pad.clear_modulated_x();
                                                   }),
                            store.watch_modulation(y_id, [&pad](std::optional<float> played) {
                                if (played)
                                    pad.set_modulated_y(*played);
                                else
                                    pad.clear_modulated_y();
                            }));
}

/// Range slider ↔ parameter (normalized), as the knob. Synced from the
/// parameter without notifying, so playback never echoes a write back.
[[nodiscard]] inline ParameterBinding
bind_parameter(RangeSlider& slider, state::StateStore& store, state::ParamID id) {
    auto model = std::make_shared<StateStoreParamModel>(store);
    auto binding = bind_parameter(slider, *model, model->handle(id));
    detail::keep_model_alive_in_controls(slider, model);
    return std::move(binding).with_store_display(model,
                                                 detail::watch_modulated_display(slider, store, id));
}

/// ComboBox ↔ stepped/index parameter. A selection is a one-shot gesture so
/// the host records the discrete change; automation playback drives the
/// selection back (via set_selected_silent, so it does not re-fire on_change).
[[nodiscard]] inline ParameterBinding
bind_parameter(ComboBox& combo, state::StateStore& store, state::ParamID id) {
    combo.set_selected_silent(static_cast<int>(store.get_value(id)));
    combo.on_change = [&store, id](int index) {
        store.begin_gesture(id);
        store.set_value(id, static_cast<float>(index));
        store.end_gesture(id);
    };
    return ParameterBinding(store.add_listener(
        [&combo, &store, id](state::ParamID changed, float) {
            if (changed == id) combo.set_selected_silent(static_cast<int>(store.get_value(id)));
        },
        state::ListenerThread::Main,
        state::ListenerRestoreBehavior::Reconcile));
}

/// DesignStepper ↔ stepped/index parameter (same contract as ComboBox):
/// user steps are one-shot gestures; automation playback drives the selection
/// via set_selected_silent (which does not re-fire on_select).
[[nodiscard]] inline ParameterBinding
bind_parameter(DesignStepper& stepper, state::StateStore& store, state::ParamID id) {
    stepper.set_selected_silent(static_cast<int>(store.get_value(id)));
    stepper.on_select = [&store, id](int index) {
        store.begin_gesture(id);
        store.set_value(id, static_cast<float>(index));
        store.end_gesture(id);
    };
    return ParameterBinding(store.add_listener(
        [&stepper, &store, id](state::ParamID changed, float) {
            if (changed == id) stepper.set_selected_silent(static_cast<int>(store.get_value(id)));
        },
        state::ListenerThread::Main,
        state::ListenerRestoreBehavior::Reconcile));
}

/// Toggle (switch) ↔ parameter, as a one-shot gesture per flip.
[[nodiscard]] inline ParameterBinding
bind_parameter(Toggle& toggle, state::StateStore& store, state::ParamID id) {
    toggle.set_on(store.get_value(id) >= 0.5f);
    toggle.on_toggle = [&store, id](bool on) {
        store.begin_gesture(id);
        store.set_value(id, on ? 1.0f : 0.0f);
        store.end_gesture(id);
    };
    return ParameterBinding(store.add_listener(
        [&toggle, &store, id](state::ParamID changed, float) {
            if (changed == id) toggle.set_on(store.get_value(id) >= 0.5f);
        },
        state::ListenerThread::Main,
        state::ListenerRestoreBehavior::Reconcile));
}

/// Checkbox ↔ parameter, as a one-shot gesture per flip.
[[nodiscard]] inline ParameterBinding
bind_parameter(Checkbox& box, state::StateStore& store, state::ParamID id) {
    box.set_checked(store.get_value(id) >= 0.5f);
    box.on_change = [&store, id](bool on) {
        store.begin_gesture(id);
        store.set_value(id, on ? 1.0f : 0.0f);
        store.end_gesture(id);
    };
    return ParameterBinding(store.add_listener(
        [&box, &store, id](state::ParamID changed, float) {
            if (changed == id) box.set_checked(store.get_value(id) >= 0.5f);
        },
        state::ListenerThread::Main,
        state::ListenerRestoreBehavior::Reconcile));
}

/// Toggle button ↔ parameter. A press is a complete one-shot gesture so
/// the host records the discrete change.
[[nodiscard]] inline ParameterBinding
bind_parameter(ToggleButton& button, state::StateStore& store, state::ParamID id) {
    button.set_on(store.get_value(id) >= 0.5f);
    button.on_toggle = [&store, id](bool on) {
        store.begin_gesture(id);
        store.set_value(id, on ? 1.0f : 0.0f);
        store.end_gesture(id);
    };
    return ParameterBinding(store.add_listener(
        [&button, &store, id](state::ParamID changed, float) {
            if (changed == id) button.set_on(store.get_value(id) >= 0.5f);
        },
        state::ListenerThread::Main,
        state::ListenerRestoreBehavior::Reconcile));
}

} // namespace vellum::view
