#include <vellum/authoring/js_application.hpp>

#include "application_json.hpp"
#include "rendered_tree_materializer.hpp"

#include <vellum/view/script_engine.hpp>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <exception>
#include <limits>
#include <optional>
#include <utility>
#include <vector>

// JsApplication on the framework's QuickJS engine, for hosts without
// JavaScriptCore. js_application.mm is the macOS implementation; both run
// js_application_test.cpp, which holds them to the same behavior.
namespace vellum::authoring {
namespace {

using application_json::Object;
using application_json::Value;

constexpr std::size_t kMaximumBundleBytes = 16U * 1024U * 1024U;
constexpr std::size_t kMaximumJsonBytes = 16U * 1024U * 1024U;
constexpr std::uint64_t kMaximumTimerDelayMilliseconds = 24ULL * 60ULL * 60ULL * 1000ULL;
constexpr std::string_view kProtocol = "vellum.authoring-host.v1";

// Script values cannot leave the engine, so this script keeps the timer
// callbacks and turns every outcome, a thrown error included, into an array of
// strings. It runs before the bundle and keeps its own references to the
// built-ins, so a bundle that replaces one does not change it.
constexpr const char* kHostScript = R"JS(
(() => {
  "use strict";
  const { schedule, cancel, clock } = globalThis.__vellumNative;
  delete globalThis.__vellumNative;
  const parse = JSON.parse, string = String, number = Number, evaluate = eval;
  const { apply, defineProperty } = Reflect;
  const split = Function.prototype.call.bind(String.prototype.split);
  const join = Function.prototype.call.bind(Array.prototype.join);
  const callbacks = new Map();
  const get = callbacks.get.bind(callbacks), set = callbacks.set.bind(callbacks);
  const remove = callbacks.delete.bind(callbacks);
  const isObject = (value) =>
    (typeof value === "object" && value !== null) || typeof value === "function";
  globalThis.setTimeout = (callback, delay) => {
    if (!isObject(callback)) throw new Error("setTimeout callback must be callable");
    const id = schedule(number(delay));
    set(id, callback);
    return id;
  };
  globalThis.clearTimeout = (id) => {
    const cancelled = cancel(number(id));
    if (cancelled) remove(cancelled);
  };
  if (clock) {
    // A fixed epoch keeps `Date.now()` arithmetic stable across runs.
    const epoch = 1700000000000;
    Date.now = () => epoch + clock();
    globalThis.performance = { now: () => clock() };
  }
  // The engine has no locale data and would ignore the locale and the options.
  for (const type of [Number, Date]) {
    for (const name of ["toLocaleString", "toLocaleDateString", "toLocaleTimeString"]) {
      if (!(name in type.prototype)) continue;
      type.prototype[name] = () => {
        throw new Error(`${type.name}.prototype.${name} is not available on this system: ` +
                        "its script engine has no locale data");
      };
    }
  }
  const describe = (error) => {
    let message = "JavaScript exception";
    try { message = split(string(error), "\0").join("\uFFFD"); } catch {}
    const mapper = globalThis.__vellumMapExceptionJSON;
    if (!isObject(mapper)) return ["throw", message, "missing"];
    try {
      const mapped = mapper(error);
      if (typeof mapped === "string") return ["throw", message, "mapped", mapped];
    } catch {}
    return ["throw", message, "invalid"];
  };
  // A thrown null or undefined is no error, as in JavaScriptCore's interface.
  const outcome = (body) => {
    try {
      const value = body();
      // The engine's interface has no strings with a NUL, so they travel in parts.
      if (typeof value === "string") return ["string", ...split(value, "\0")];
      if (typeof value === "boolean") return ["boolean", value ? "1" : ""];
      return ["other"];
    } catch (error) {
      return error === null || error === undefined ? ["other"] : describe(error);
    }
  };
  const bridge = () => globalThis.__vellum;
  const services = () => {
    const responses = globalThis.__vellumServiceHost?.responses;
    return isObject(responses?.push) ? responses : undefined;
  };
  const operations = {
    load: (source) => { evaluate(source); },
    protocol: () => string(bridge()?.protocol),
    has: (name) => isObject(bridge()?.[name]),
    defines: (name) => bridge()?.[name] !== undefined,
    call: (name) => bridge()[name](),
    callWith: (name, argument) => bridge()[name](argument),
    dispatch: (request) => bridge().dispatchJSON(request, true),
    truthy: (name) => Boolean(bridge()[name]()),
    timer: (id) => {
      const callback = get(number(id));
      remove(number(id));
      callback();
    },
    configureServices: (capabilities) => {
      globalThis.__vellumServiceHost = {
        capabilities: parse(capabilities),
        responses: [], requests: [],
        request(request) {
          this.requests.push(request);
          const response = this.responses.shift();
          if (!response) return Promise.reject(new Error("no queued service response"));
          return Promise.resolve({ ...response, id: request.id });
        }
      };
    },
    enqueueService: (response) => {
      const responses = services();
      if (!responses) return false;
      responses.push(parse(response));
      return true;
    },
    servicesIdle: () => {
      const length = services()?.length;
      return typeof length === "number" ? string(length | 0) : false;
    },
  };
  defineProperty(globalThis, "__vellumHostCall", {
    value: (name, ...values) => outcome(() => {
      for (let index = 0; index < values.length; ++index) {
        if (typeof values[index] !== "string") values[index] = join(values[index], "\0");
      }
      return apply(operations[name], undefined, values);
    }),
  });
})();
)JS";

/// `text` for the host script: a string, or its parts when it holds a NUL.
choc::value::Value script_text(std::string_view text) {
    if (text.find('\0') == std::string_view::npos) return choc::value::createString(text);
    auto parts = choc::value::createEmptyArray();
    while (true) {
        const std::size_t end = text.find('\0');
        parts.addArrayElement(choc::value::createString(text.substr(0, end)));
        if (end == std::string_view::npos) return parts;
        text.remove_prefix(end + 1U);
    }
}

void set_error(std::string* destination, std::string value) {
    if (destination != nullptr) *destination = std::move(value);
}

Value text_value(std::string_view text) { return Value(std::string(text)); }

/// The canonical text of `object`, unless it is not one or is too large.
std::optional<std::string> json_object(const Value& object) {
    if (!object.is_object()) return std::nullopt;
    std::string text = application_json::write_sorted(object);
    if (text.size() > kMaximumJsonBytes) return std::nullopt;
    return text;
}

}  // namespace

class JsApplication::Impl final {
public:
    Impl() : engine_(view::JsEngineType::quickjs) {}

    bool initialize(std::string_view bundle, const JsApplicationOptions& options,
                    std::string* error) {
        if (bundle.empty() || bundle.size() > kMaximumBundleBytes) {
            set_error(error, "JavaScript bundle is empty or exceeds 16 MiB");
            return false;
        }
        if (!application_json::valid_utf8(bundle)) {
            set_error(error, "JavaScript bundle is not valid UTF-8");
            return false;
        }
        images_ = options.images;
        try {
            view::HostObjectDescriptor native;
            native.methods.push_back({"schedule", [this](const choc::value::Value* args, std::size_t) {
                return choc::value::createFloat64(static_cast<double>(schedule_timer(as_number(args[0]))));
            }});
            native.methods.push_back({"cancel", [this](const choc::value::Value* args, std::size_t) {
                return choc::value::createFloat64(static_cast<double>(cancel_timer(as_number(args[0]))));
            }});
            if (options.manual_clock) {
                native.methods.push_back({"clock", [this](const choc::value::Value*, std::size_t) {
                    ++manual_clock_reads_;
                    return choc::value::createFloat64(static_cast<double>(clock_milliseconds_));
                }});
            }
            engine_.register_host_object("__vellumNative", std::move(native));
            engine_.evaluate(kHostScript);
        } catch (const std::exception& failure) {
            return fail("VELLUM_SOURCE_MAP_MISSING", failure.what(), error);
        }
        Outcome loaded;
        if (!call(loaded, error, "load", bundle)) return false;
        Outcome protocol;
        if (!call(protocol, error, "protocol") || protocol.text != kProtocol) {
            set_error(error, "bundle did not mount the vellum.authoring-host.v1 bridge");
            return false;
        }
        return true;
    }

    bool render(RenderedApplication& output, std::string* error) {
        return call_tree("renderJSON", output, error, "call", "renderJSON");
    }

    bool dispatch(std::string_view action, std::string_view payload_json,
                  RenderedApplication& output, std::string* error) {
        if (payload_json.size() > kMaximumJsonBytes) {
            set_error(error, "event payload exceeds 16 MiB");
            return false;
        }
        if (action.empty() || !application_json::valid_utf8(action)) {
            set_error(error, "event action must be non-empty valid UTF-8");
            return false;
        }
        if (!application_json::valid_utf8(payload_json)) {
            set_error(error, "event payload is not valid UTF-8");
            return false;
        }
        Value payload;
        if (!application_json::parse_any(payload_json.empty() ? "null" : payload_json, payload)) {
            set_error(error, "event payload is not valid JSON");
            return false;
        }
        Object request;
        request.push_back({"protocol", text_value(kProtocol)});
        request.push_back({"action", text_value(action)});
        request.push_back({"payload", std::move(payload)});
        return call_tree("dispatchJSON", output, error, "dispatch",
                         application_json::write_sorted(Value(std::move(request))));
    }

    bool configure_service_host(std::string_view capabilities_json, std::string* error) {
        Value capabilities;
        if (!application_json::parse(capabilities_json, capabilities) || !capabilities.is_object()) {
            set_error(error, "service capabilities must be a JSON object");
            return false;
        }
        Outcome outcome;
        return call(outcome, error, "configureServices", application_json::write_sorted(capabilities));
    }

    bool enqueue_service_response(std::string_view response_json, std::string* error) {
        Value response;
        if (!application_json::parse(response_json, response) || !response.is_object()) {
            set_error(error, "service response must be a JSON object");
            return false;
        }
        if (number_or_bool(response["ok"]) == 0.0 &&
            equals(response["error"]["code"], "capability-denied")) {
            // A denied capability rejects before a provider request exists.
            // Do not leave its illustrative response queued for the next
            // granted service operation.
            return true;
        }
        Outcome outcome;
        if (!call(outcome, error, "enqueueService", application_json::write_sorted(response))) {
            return false;
        }
        if (outcome.is_true()) return true;
        set_error(error, "native service host is not configured");
        return false;
    }

    bool service_response_queue_empty(bool& empty, std::string* error) {
        empty = false;
        Outcome outcome;
        if (!call(outcome, error, "servicesIdle")) return false;
        if (outcome.kind != "string") {
            set_error(error, "native service host is not configured");
            return false;
        }
        empty = outcome.text == "0";
        return true;
    }

    bool has_command(std::string_view command, bool& present, std::string* error) {
        present = false;
        if (!valid_command(command, error)) return false;
        bool available = false;
        if (!has_method("hasCommand", available, error)) return false;
        if (!available) {
            set_error(error, "application bridge does not expose the command registry");
            return false;
        }
        Outcome outcome;
        if (!call(outcome, error, "callWith", "hasCommand", command)) return false;
        if (outcome.kind != "boolean") {
            set_error(error, "application command registry returned a non-boolean result");
            return false;
        }
        present = outcome.is_true();
        return true;
    }

    bool invoke_command(std::string_view command, RenderedApplication& output,
                        bool& changed, std::string* error) {
        changed = false;
        if (!valid_command(command, error)) return false;
        bool available = false;
        if (!has_method("invokeCommand", available, error)) return false;
        if (!available) {
            set_error(error, "application bridge cannot invoke commands");
            return false;
        }
        std::string result;
        if (!call_string("invokeCommand", result, error, "callWith", "invokeCommand", command)) {
            return false;
        }
        Value envelope;
        if (!application_json::parse(result, envelope) || !envelope.is_object()) {
            set_error(error, "command result is not a JSON object");
            return false;
        }
        // The bridge names the command it ran and counts its handler's runs.
        // A result that does neither did not run this command's handler.
        const auto invocations = number_or_bool(envelope["invocations"]);
        const auto changed_value = number_or_bool(envelope["changed"]);
        if (!equals(envelope["command"], command) || !invocations || *invocations < 1.0 ||
            !changed_value) {
            set_error(error, "command result does not record its handler running");
            return false;
        }
        if (!materialize(result, output, error)) return false;
        changed = *changed_value != 0.0;
        return true;
    }

    bool snapshot(std::string& output, std::string* error, bool model_only = false) {
        Outcome defined;
        if (model_only && !call(defined, error, "defines", "snapshotModelJSON")) return false;
        const bool dedicated_model = defined.is_true();
        const std::string_view method = dedicated_model ? "snapshotModelJSON" : "snapshotStateJSON";
        std::string result;
        if (!call_string(method, result, error, "call", method)) return false;
        if (model_only && !dedicated_model) {
            // Released v1 bundles expose only the persistence snapshot.
            Value raw;
            if (!application_json::parse_any(result, raw)) {
                set_error(error, "legacy state snapshot is not JSON");
                return false;
            }
            if (equals(raw["protocol"], kProtocol)) {
                const Value& model = raw["state"]["model"];
                if (!model.present()) {
                    set_error(error, "legacy state snapshot has no application model");
                    return false;
                }
                Object state;
                state.push_back({"model", model});
                Object projected;
                projected.push_back({"protocol", text_value(kProtocol)});
                projected.push_back({"state", Value(std::move(state))});
                auto text = json_object(Value(std::move(projected)));
                if (!text) {
                    set_error(error, "could not encode the legacy application model");
                    return false;
                }
                result = std::move(*text);
            }
        }
        if (result.size() > kMaximumJsonBytes) {
            set_error(error, "state snapshot exceeds 16 MiB");
            return false;
        }
        output = std::move(result);
        return true;
    }

    bool restore(std::string_view snapshot, RenderedApplication& output, std::string* error) {
        if (snapshot.size() > kMaximumJsonBytes) {
            set_error(error, "state snapshot exceeds 16 MiB");
            return false;
        }
        if (!application_json::valid_utf8(snapshot)) {
            set_error(error, "state snapshot is not valid UTF-8");
            return false;
        }
        return call_tree("restoreStateJSON", output, error, "callWith", "restoreStateJSON", snapshot);
    }

    bool pump(std::uint64_t advance_milliseconds, std::size_t maximum_tasks,
              RenderedApplication& output, PumpResult& result, std::string* error) {
        result = {};
        if (maximum_tasks == 0U) {
            set_error(error, "JavaScript pump maximum_tasks must be positive");
            return false;
        }
        if (advance_milliseconds >
            std::numeric_limits<std::uint64_t>::max() - clock_milliseconds_) {
            set_error(error, "JavaScript timer clock overflow");
            return false;
        }
        clock_milliseconds_ += advance_milliseconds;
        if (!run_ready_tasks(maximum_tasks, result.tasks_executed, error)) return false;
        if (has_ready_timer()) {
            set_error(error, "JavaScript pump task limit exceeded");
            return false;
        }
        bool dirty = false;
        if (!settle(output, result, dirty, error)) return false;
        result.idle = timers_.empty() && !dirty;
        return true;
    }

    bool wait_for_idle(std::size_t maximum_tasks, RenderedApplication& output,
                       PumpResult& result, std::string* error) {
        result = {};
        if (maximum_tasks == 0U) {
            set_error(error, "JavaScript wait_for_idle maximum_tasks must be positive");
            return false;
        }
        while (!timers_.empty()) {
            clock_milliseconds_ = std::max(clock_milliseconds_, next_timer()->due);
            std::size_t executed = 0U;
            if (!run_ready_tasks(maximum_tasks - result.tasks_executed, executed, error)) return false;
            result.tasks_executed += executed;
            if (result.tasks_executed >= maximum_tasks && !timers_.empty()) {
                set_error(error, "JavaScript wait_for_idle task limit exceeded");
                return false;
            }
        }
        bool dirty = false;
        if (!settle(output, result, dirty, error)) return false;
        result.idle = !dirty;
        return true;
    }

    [[nodiscard]] std::string last_diagnostic_json() const { return last_diagnostic_json_; }
    [[nodiscard]] std::uint64_t clock_milliseconds() const { return clock_milliseconds_; }
    [[nodiscard]] std::uint64_t manual_clock_reads() const { return manual_clock_reads_; }

private:
    struct Timer final {
        std::uint64_t id = 0;
        std::uint64_t due = 0;
    };

    /// What a call into the script produced: a string, a boolean ("1" when
    /// true) or another value.
    struct Outcome final {
        std::string kind;
        std::string text;
        [[nodiscard]] bool is_true() const { return kind == "boolean" && !text.empty(); }
    };

    static double as_number(const choc::value::Value& value) {
        return value.isInt() || value.isFloat() ? value.getWithDefault<double>(0.0)
                                                : std::numeric_limits<double>::quiet_NaN();
    }

    std::uint64_t schedule_timer(double delay) {
        const double bounded = std::isfinite(delay)
            ? std::clamp(delay, 0.0, static_cast<double>(kMaximumTimerDelayMilliseconds))
            : 0.0;
        const auto milliseconds = static_cast<std::uint64_t>(std::ceil(bounded));
        const std::uint64_t identifier = next_timer_id_++;
        timers_.push_back({identifier, clock_milliseconds_ + milliseconds});
        return identifier;
    }

    /// The timer it removed, or 0.
    std::uint64_t cancel_timer(double identifier) {
        if (!std::isfinite(identifier) || identifier < 1.0 ||
            identifier >= static_cast<double>(next_timer_id_)) {
            return 0U;
        }
        const auto value = static_cast<std::uint64_t>(identifier);
        return std::erase_if(timers_, [value](const Timer& timer) { return timer.id == value; }) != 0U
            ? value : 0U;
    }

    /// The timer due first; of several, the one set first.
    std::vector<Timer>::iterator next_timer() {
        return std::min_element(timers_.begin(), timers_.end(), [](const Timer& left, const Timer& right) {
            return left.due < right.due;
        });
    }

    [[nodiscard]] bool has_ready_timer() const {
        return std::any_of(timers_.begin(), timers_.end(), [&](const Timer& timer) {
            return timer.due <= clock_milliseconds_;
        });
    }

    bool run_ready_tasks(std::size_t maximum_tasks, std::size_t& executed, std::string* error) {
        executed = 0U;
        while (executed < maximum_tasks) {
            const auto next = next_timer();
            if (next == timers_.end() || next->due > clock_milliseconds_) break;
            const std::string id = std::to_string(next->id);
            timers_.erase(next);
            Outcome outcome;
            if (!call(outcome, error, "timer", id)) return false;
            ++executed;
        }
        return true;
    }

    bool has_method(std::string_view name, bool& available, std::string* error) {
        Outcome outcome;
        if (!call(outcome, error, "has", name)) return false;
        available = outcome.is_true();
        return true;
    }

    bool bridge_dirty(bool& dirty, std::string* error) {
        dirty = false;
        bool available = false;
        if (!has_method("isDirty", available, error)) return false;
        if (!available) return true;
        Outcome outcome;
        if (!call(outcome, error, "truthy", "isDirty")) return false;
        dirty = outcome.is_true();
        return true;
    }

    /// Renders a dirty tree and reports whether the bridge is still dirty.
    bool settle(RenderedApplication& output, PumpResult& result, bool& dirty, std::string* error) {
        if (!bridge_dirty(dirty, error)) return false;
        if (!dirty) return true;
        bool available = false;
        if (!has_method("pumpJSON", available, error)) return false;
        if (!available) return true;
        if (!call_tree("pumpJSON", output, error, "call", "pumpJSON")) return false;
        result.rendered = true;
        return bridge_dirty(dirty, error);
    }

    static bool valid_command(std::string_view command, std::string* error) {
        if (!command.empty() && application_json::valid_utf8(command)) return true;
        set_error(error, "command must be non-empty valid UTF-8");
        return false;
    }

    /// Runs one operation of the host script, then the promise jobs it queued.
    /// Returns false with a diagnostic when script threw.
    template <typename... Arguments>
    bool call(Outcome& outcome, std::string* error, std::string_view operation,
              const Arguments&... arguments) {
        std::vector<std::string> values;
        try {
            const choc::value::Value result = engine_.invoke(
                "__vellumHostCall", std::string(operation), script_text(arguments)...);
            engine_.pump_message_loop();
            if (!result.isArray() || result.size() == 0U) {
                return fail("VELLUM_SOURCE_MAP_MISSING", "the script engine returned no result", error);
            }
            for (std::uint32_t index = 0; index < result.size(); ++index) {
                values.emplace_back(std::string(result[index].getString()));
            }
        } catch (const std::exception& failure) {
            // The engine itself gave up, for example for want of memory.
            return fail("VELLUM_SOURCE_MAP_MISSING", failure.what(), error);
        }
        if (values[0] != "throw") {
            outcome = {std::move(values[0]), {}};
            for (std::size_t index = 1; index < values.size(); ++index) {
                if (index > 1U) outcome.text.push_back('\0');
                outcome.text += values[index];
            }
            return true;
        }
        values.resize(4U);
        if (values[2] == "missing") return fail("VELLUM_SOURCE_MAP_MISSING", values[1], error);
        Value diagnostic;
        if (values[2] == "mapped" && application_json::parse(values[3], diagnostic) &&
            equals(diagnostic["protocol"], "vellum.authoring-host.v2") &&
            equals(diagnostic["kind"], "diagnostic") &&
            equals(diagnostic["code"], "VELLUM_RUNTIME_EXCEPTION") &&
            diagnostic["message"].is_string() && diagnostic["source"].is_object() &&
            diagnostic["stack"].is_array()) {
            if (auto canonical = json_object(diagnostic)) {
                last_diagnostic_json_ = std::move(*canonical);
                set_error(error, last_diagnostic_json_);
                return false;
            }
        }
        return fail("VELLUM_SOURCE_MAP_INVALID", values[1], error);
    }

    /// Records an exception that has no source position. Always returns false.
    bool fail(std::string_view code, std::string_view message, std::string* error) {
        Object diagnostic;
        diagnostic.push_back({"protocol", text_value("vellum.authoring-host.v2")});
        diagnostic.push_back({"kind", text_value("diagnostic")});
        diagnostic.push_back({"severity", text_value("error")});
        diagnostic.push_back({"code", text_value(code)});
        diagnostic.push_back({"message", text_value(message)});
        last_diagnostic_json_ = application_json::write_sorted(Value(std::move(diagnostic)));
        set_error(error, last_diagnostic_json_);
        return false;
    }

    template <typename... Arguments>
    bool call_string(std::string_view method, std::string& result, std::string* error,
                     std::string_view operation, const Arguments&... arguments) {
        Outcome outcome;
        if (!call(outcome, error, operation, arguments...)) return false;
        if (outcome.kind != "string") {
            set_error(error, "JavaScript authoring bridge method did not return a string: " +
                                 std::string(method));
            return false;
        }
        result = std::move(outcome.text);
        return true;
    }

    template <typename... Arguments>
    bool call_tree(std::string_view method, RenderedApplication& output, std::string* error,
                   std::string_view operation, const Arguments&... arguments) {
        std::string result;
        return call_string(method, result, error, operation, arguments...) &&
            materialize(result, output, error);
    }

    bool materialize(std::string_view json, RenderedApplication& output, std::string* error) {
        if (!materialize_rendered_tree(json, output, error)) return false;
        output.scene.images = images_;
        return true;
    }

    std::vector<std::shared_ptr<const vellum::graphics::ImageAsset>> images_;
    view::ScriptEngine engine_;
    /// In the order they were set.
    std::vector<Timer> timers_;
    std::uint64_t clock_milliseconds_ = 0;
    std::uint64_t manual_clock_reads_ = 0;
    std::uint64_t next_timer_id_ = 1;
    std::string last_diagnostic_json_;
};

JsApplication::JsApplication(std::unique_ptr<Impl> impl) noexcept : impl_(std::move(impl)) {}
JsApplication::~JsApplication() = default;
JsApplication::JsApplication(JsApplication&&) noexcept = default;
JsApplication& JsApplication::operator=(JsApplication&&) noexcept = default;

std::unique_ptr<JsApplication> JsApplication::create(std::string_view bundle, std::string* error) {
    return create(bundle, JsApplicationOptions{}, error);
}

std::unique_ptr<JsApplication> JsApplication::create(
    std::string_view bundle, const JsApplicationOptions& options, std::string* error) {
    std::unique_ptr<Impl> implementation;
    try {
        implementation = std::make_unique<Impl>();
    } catch (const std::exception& failure) {
        set_error(error, std::string("the script engine did not start: ") + failure.what());
        return nullptr;
    }
    if (!implementation->initialize(bundle, options, error)) return nullptr;
    return std::unique_ptr<JsApplication>(new JsApplication(std::move(implementation)));
}

bool JsApplication::render(RenderedApplication& output, std::string* error) {
    return impl_->render(output, error);
}

bool JsApplication::dispatch(std::string_view action, std::string_view payload_json,
                             RenderedApplication& output, std::string* error) {
    return impl_->dispatch(action, payload_json, output, error);
}

bool JsApplication::configure_service_host(std::string_view capabilities_json, std::string* error) {
    return impl_->configure_service_host(capabilities_json, error);
}

bool JsApplication::enqueue_service_response(std::string_view response_json, std::string* error) {
    return impl_->enqueue_service_response(response_json, error);
}

bool JsApplication::service_response_queue_empty(bool& empty, std::string* error) {
    return impl_->service_response_queue_empty(empty, error);
}

bool JsApplication::has_command(std::string_view command, bool& present, std::string* error) {
    return impl_->has_command(command, present, error);
}

bool JsApplication::invoke_command(std::string_view command, RenderedApplication& output,
                                   bool& changed, std::string* error) {
    return impl_->invoke_command(command, output, changed, error);
}

bool JsApplication::snapshot_state(std::string& output_json, std::string* error) {
    return impl_->snapshot(output_json, error);
}

bool JsApplication::snapshot_model(std::string& output_json, std::string* error) {
    return impl_->snapshot(output_json, error, true);
}

bool JsApplication::restore_state(std::string_view snapshot_json, RenderedApplication& output,
                                  std::string* error) {
    return impl_->restore(snapshot_json, output, error);
}

bool JsApplication::pump(std::uint64_t advance_milliseconds, std::size_t maximum_tasks,
                         RenderedApplication& output, PumpResult& result, std::string* error) {
    return impl_->pump(advance_milliseconds, maximum_tasks, output, result, error);
}

bool JsApplication::wait_for_idle(std::size_t maximum_tasks, RenderedApplication& output,
                                  PumpResult& result, std::string* error) {
    return impl_->wait_for_idle(maximum_tasks, output, result, error);
}

std::uint64_t JsApplication::clock_milliseconds() const { return impl_->clock_milliseconds(); }
std::uint64_t JsApplication::manual_clock_reads() const { return impl_->manual_clock_reads(); }
std::string JsApplication::last_diagnostic_json() const { return impl_->last_diagnostic_json(); }

}  // namespace vellum::authoring
