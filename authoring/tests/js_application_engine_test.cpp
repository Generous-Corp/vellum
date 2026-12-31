#include <vellum/authoring/js_application.hpp>

#include <array>
#include <initializer_list>
#include <iostream>
#include <memory>
#include <string>
#include <string_view>

// What an application may rely on whichever script engine runs it. CMake builds
// this file against every implementation of JsApplication.
namespace {

using vellum::authoring::JsApplication;
using vellum::authoring::JsApplicationOptions;
using vellum::authoring::PumpResult;
using vellum::authoring::RenderedApplication;
using namespace std::string_view_literals;

bool ok = true;

bool expect(bool condition, std::string_view message, std::string_view detail = {}) {
    if (!condition) {
        std::cerr << "FAILED: " << message << (detail.empty() ? "" : ": ") << detail << '\n';
        ok = false;
    }
    return condition;
}

// A bridge that shows `log` as its text. `show` adds to it.
constexpr std::string_view kBridge = R"JS(
const log = [];
let dirty = false;
const show = (value) => { log.push(String(value)); dirty = true; };
const tree = () => {
  dirty = false;
  return JSON.stringify({ protocol: "vellum.authoring-host.v1", tree: {
    type: "stack", id: "screen", style: { width: 200, height: 100 }, children: [
      { type: "text", id: "log", children: [
        { type: "text-run", id: "log/run", text: log.join(" "), children: [] }] }] } });
};
globalThis.__vellum = {
  protocol: "vellum.authoring-host.v1",
  renderJSON: tree, pumpJSON: tree, isDirty: () => dirty,
  dispatchJSON(request, native) {
    const { protocol, action, payload } = JSON.parse(request);
    if (protocol !== this.protocol || native !== true) throw new Error("bad request");
    handlers[action](payload);
    return tree();
  },
  restoreStateJSON: (state) => { show(state); return tree(); },
};
const handlers = {};
)JS";

struct App final {
    std::unique_ptr<JsApplication> application;
    RenderedApplication rendered;
    std::string error;

    explicit App(std::string_view script, const JsApplicationOptions& options = {}) {
        application = JsApplication::create(std::string(kBridge) + std::string(script), options, &error);
        expect(application != nullptr, "the application starts", error);
    }
    bool dispatch(std::string_view action, std::string_view payload = "null") {
        return application->dispatch(action, payload, rendered, &error);
    }
    bool pump(std::uint64_t milliseconds, PumpResult& result, std::size_t tasks = 16U) {
        return application->pump(milliseconds, tasks, rendered, result, &error);
    }
    [[nodiscard]] std::string shown() const {
        const auto* node = vellum::graphics::find_node(rendered.scene, "log");
        return node == nullptr ? std::string("no log") : node->text;
    }
    void shows(std::string_view text, std::string_view message) const {
        expect(shown() == text, message, shown() + " | " + error);
    }
};

void refuses(std::string_view script, std::string_view reason) {
    std::string error;
    expect(JsApplication::create(script, &error) == nullptr, "the bundle is refused", script.substr(0, 60));
    expect(error.find(reason) != std::string::npos, reason, error);
}

void bundles() {
    refuses("", "empty or exceeds 16 MiB");
    refuses("globalThis.x = '\xFF'", "not valid UTF-8");
    refuses("globalThis.__vellum = { protocol: 'vellum.authoring-host.v2' }", "did not mount");
    refuses("globalThis.__vellum = null", "did not mount");
    refuses("let = = 3", "VELLUM_SOURCE_MAP_MISSING");
    refuses("throw new Error('boot failed')", "Error: boot failed");
    refuses("throw 'plain text'", "\"message\":\"plain text\"");
    // What follows a NUL is part of the bundle.
    App app("show(\"a\0b\".length); show(\"end\");"sv);
    expect(app.application->render(app.rendered, &app.error), "a bundle with a NUL renders", app.error);
    app.shows("3 end", "and runs to its end");
}

// An engine may lack a feature, but must say so.
void missing_features() {
    for (const auto& [script, result, name] : std::initializer_list<std::array<std::string_view, 3>>{
             {"new Intl.NumberFormat('en-US').format(1234)", "1,234", "Intl"},
             {"BigInt(7)", "7", "BigInt"},
             {"typeof new WeakRef({})", "object", "WeakRef"},
             {"(1234).toLocaleString('en-US')", "1,234", "Number.prototype.toLocaleString is not available"},
             {"new Date(0).toLocaleDateString('en-US', { timeZone: 'UTC', year: 'numeric' })", "1970",
              "Date.prototype.toLocaleDateString is not available"}}) {
        std::string error;
        const std::string bundle = "throw 'result:' + (" + std::string(script) + ")";
        (void)JsApplication::create(bundle, &error);
        const bool works = error.find("result:" + std::string(result) + "\"") != std::string::npos;
        expect(works || (error.find("result:") == std::string::npos && error.find(name) != std::string::npos),
               script, error);
    }
}

void payloads() {
    App app("handlers.show = (payload) => show(JSON.stringify(payload));");
    for (const auto payload : {"null"sv, "true"sv, "-2.5"sv, R"("a\u00e9\ud83d\ude00\/")"sv, "[1,[2,{}]]"sv,
                               R"({"a":{"b":null}})"sv}) {
        app = App("handlers.show = (payload) => show(JSON.stringify(payload));");
        expect(app.dispatch("show", payload), "a payload is delivered", app.error);
        app.shows(payload == R"("a\u00e9\ud83d\ude00\/")"sv ? "\"a\xC3\xA9\xF0\x9F\x98\x80/\"" : payload,
                  "a payload arrives unchanged");
    }
    app = App("handlers.show = (payload) => show(JSON.stringify(payload));");
    expect(app.dispatch("show", "") && app.shown() == "null", "no payload is null", app.error);
    for (const auto payload : {"{"sv, "1,"sv, "undefined"sv, "'a'"sv}) {
        expect(!app.dispatch("show", payload) && app.error == "event payload is not valid JSON",
               "a malformed payload is refused", app.error);
    }
    expect(!app.dispatch("", "null") && app.error == "event action must be non-empty valid UTF-8",
           "an empty action is refused", app.error);
    expect(app.application->restore_state("{\"k\":1}", app.rendered, &app.error), "state is restored");
    app.shows("null {\"k\":1}", "the bridge receives the snapshot text");
}

void timers() {
    App app(R"JS(
      setTimeout(() => show("c"), 10);
      setTimeout(() => show("b"), 4.2);
      setTimeout(() => show("a"));
      setTimeout(() => show("negative"), -5);
      setTimeout(() => show("text"), "3");
      setTimeout(() => show("nan"), NaN);
      const gone = setTimeout(() => show("gone"), 1);
      clearTimeout(gone + 0.5);
      clearTimeout(undefined); clearTimeout(-1); clearTimeout(1e300);
      show(typeof gone + (setTimeout(() => {}, 1) > gone));
      try { setTimeout("show(1)", 0); } catch (error) { show(error.message); }
    )JS");
    expect(app.application->render(app.rendered, &app.error), "the first render", app.error);
    app.shows("numbertrue setTimeout callback must be callable", "timer ids are increasing numbers");
    PumpResult result;
    expect(app.pump(0, result) && result.tasks_executed == 3U && result.rendered && !result.idle,
           "due timers run", app.error);
    app.shows("numbertrue setTimeout callback must be callable a negative nan", "in the order they were set");
    expect(app.pump(4, result) && result.tasks_executed == 2U, "a delay is rounded up", app.error);
    expect(app.application->clock_milliseconds() == 4U, "the clock moves with the pump");
    expect(app.pump(1, result) && app.application->wait_for_idle(16, app.rendered, result, &app.error) &&
               result.idle && app.application->clock_milliseconds() == 10U,
           "waiting moves the clock to the last timer", app.error);
    app.shows("numbertrue setTimeout callback must be callable a negative nan text b c", "by due time");
    expect(app.pump(5, result) && result.idle && !result.rendered && result.tasks_executed == 0U,
           "an idle application stays idle", app.error);
    expect(!app.pump(1, result, 0U), "a pump needs a task limit");
}

void promises() {
    App app(R"JS(
      Promise.resolve().then(() => show("loaded"));
      handlers.start = async () => {
        show("start");
        await null;
        show("then");
        setTimeout(() => { show("timer"); Promise.resolve().then(() => show("after")); }, 0);
        setTimeout(() => show("next"), 0);
      };
      handlers.reject = () => { Promise.reject(new Error("nobody listens")); show("rejected"); };
    )JS");
    expect(app.dispatch("start"), "an asynchronous handler starts", app.error);
    app.shows("loaded start", "the result is the tree before its promises settle");
    PumpResult result;
    expect(app.pump(0, result) && result.tasks_executed == 2U, "its timers are ready", app.error);
    app.shows("loaded start then timer after next", "promises settle between two timers");
    expect(app.dispatch("reject"), "an unhandled rejection does not fail the call", app.error);
}

void exceptions() {
    App app(R"JS(
      handlers.error = () => { throw new TypeError("a \"quoted\"\nline"); };
      handlers.text = () => { throw "text"; };
      handlers.none = () => { throw undefined; };
      handlers.later = () => { setTimeout(() => { throw new Error("late"); }, 0); };
      handlers.fine = () => show("fine");
      handlers.map = () => {
        globalThis.__vellumMapExceptionJSON = (error) => JSON.stringify({
          protocol: "vellum.authoring-host.v2", kind: "diagnostic", code: "VELLUM_RUNTIME_EXCEPTION",
          message: error.message, source: {}, stack: [], own: error instanceof TypeError });
      };
      handlers.broken = () => { globalThis.__vellumMapExceptionJSON = () => { throw 1; }; };
    )JS");
    expect(app.application->last_diagnostic_json().empty(), "there is no diagnostic at first");
    expect(!app.dispatch("error"), "an exception fails the call");
    const std::string expected =
        R"({"code":"VELLUM_SOURCE_MAP_MISSING","kind":"diagnostic","message":"TypeError: a \"quoted\"\nline",)"
        R"("protocol":"vellum.authoring-host.v2","severity":"error"})";
    expect(app.error == expected && app.application->last_diagnostic_json() == expected,
           "an exception without a source map is described", app.error);
    expect(!app.dispatch("text") && app.error.find("\"message\":\"text\"") != std::string::npos,
           "a thrown string is described", app.error);
    expect(!app.dispatch("none") && app.error.find("did not return a string: dispatchJSON") != std::string::npos,
           "a thrown undefined is a missing result", app.error);
    PumpResult result;
    expect(app.dispatch("later") && !app.pump(0, result) && app.error.find("Error: late") != std::string::npos,
           "an exception in a timer fails the pump", app.error);
    expect(app.dispatch("fine") && app.shown() == "fine", "the application goes on", app.error);
    expect(app.dispatch("map") && !app.dispatch("error") &&
               app.error == R"({"code":"VELLUM_RUNTIME_EXCEPTION","kind":"diagnostic","message":"a \"quoted\"\nline",)"
                            R"("own":true,"protocol":"vellum.authoring-host.v2","source":{},"stack":[]})",
           "the mapper receives the error itself", app.error);
    expect(app.dispatch("broken") && !app.dispatch("text") &&
               app.error.find("VELLUM_SOURCE_MAP_INVALID") != std::string::npos,
           "a mapper that throws is reported", app.error);
}

void manual_clock() {
    JsApplicationOptions options;
    options.manual_clock = true;
    App app(R"JS(
      handlers.read = () => show(Date.now() + "/" + performance.now() + "/" + typeof __vellumClockNow);
    )JS", options);
    PumpResult result;
    expect(app.pump(25, result) && app.dispatch("read"), "the clock is read", app.error);
    app.shows("1700000000025/25/undefined", "script time follows the pump");
    expect(app.application->manual_clock_reads() == 2U, "reads are counted");
    App plain("handlers.read = () => show(Date.now() > 1700000000025);");
    expect(plain.dispatch("read") && plain.application->manual_clock_reads() == 0U, "the clock is optional");
    plain.shows("true", "without it, time is the system's");
}

void services() {
    App app(R"JS(
      handlers.ask = async (id) => {
        try {
          const response = await __vellumServiceHost.request({ id, kind: "ask" });
          show(response.id + "=" + response.value + "/" + __vellumServiceHost.requests.length);
        } catch (error) { show(error.message); }
      };
      handlers.capabilities = () => show(JSON.stringify(__vellumServiceHost.capabilities) +
                                         typeof __vellumNativeServiceCapabilities);
    )JS");
    auto& host = *app.application;
    bool empty = true;
    expect(!host.enqueue_service_response("{}", &app.error) &&
               app.error == "native service host is not configured", "responses need a host", app.error);
    expect(!host.service_response_queue_empty(empty, &app.error) && !empty, "so does the queue");
    for (const auto text : {"[]"sv, "1"sv, "{"sv, ""sv}) {
        expect(!host.configure_service_host(text, &app.error) &&
                   app.error == "service capabilities must be a JSON object", "capabilities are an object");
    }
    expect(host.configure_service_host(R"({"files":"denied"})", &app.error), "a host is configured", app.error);
    expect(host.service_response_queue_empty(empty, &app.error) && empty, "its queue is empty", app.error);
    expect(!host.enqueue_service_response("[1]", &app.error) &&
               app.error == "service response must be a JSON object", "a response is an object");
    expect(host.enqueue_service_response(R"({"ok":false,"error":{"code":"capability-denied"}})", &app.error) &&
               host.service_response_queue_empty(empty, &app.error) && empty, "a denied response is not queued");
    expect(host.enqueue_service_response(R"({"id":0,"ok":true,"value":"v"})", &app.error) &&
               host.service_response_queue_empty(empty, &app.error) && !empty, "a response is queued", app.error);
    PumpResult result;
    expect(app.dispatch("capabilities") && app.dispatch("ask", "7") && app.dispatch("ask", "8") &&
               app.pump(0, result), "requests are answered", app.error);
    app.shows(R"({"files":"denied"}undefined 7=v/1 no queued service response)", "each by one response");
}

void commands() {
    App without("");
    bool present = true;
    bool changed = true;
    expect(!without.application->has_command("a", present, &without.error) && !present &&
               without.error == "application bridge does not expose the command registry", "no registry");
    expect(!without.application->invoke_command("a", without.rendered, changed, &without.error) && !changed &&
               without.error == "application bridge cannot invoke commands", "no commands");
    App app(R"JS(
      __vellum.hasCommand = (name) => name === "odd" ? 1 : name === "save";
      __vellum.invokeCommand = (name) => {
        if (name === "text") return 5;
        if (name === "list") return "[]";
        if (name === "save") show("saved");
        const result = JSON.parse(tree());
        return JSON.stringify({ ...result, command: name === "other" ? "x" : name,
                                invocations: name === "never" ? 0 : 1, changed: name === "save" });
      };
    )JS");
    auto& host = *app.application;
    expect(host.has_command("save", present, &app.error) && present, "a command exists", app.error);
    expect(host.has_command("open", present, &app.error) && !present, "another does not", app.error);
    expect(!host.has_command("odd", present, &app.error) && !present &&
               app.error == "application command registry returned a non-boolean result", "a flag is a boolean");
    expect(!host.has_command("", present, &app.error) && !host.has_command("\xFF", present, &app.error) &&
               app.error == "command must be non-empty valid UTF-8", "a command has a name", app.error);
    expect(host.invoke_command("save", app.rendered, changed, &app.error) && changed, "a command runs", app.error);
    app.shows("saved", "and renders");
    expect(host.invoke_command("same", app.rendered, changed, &app.error) && !changed, "without a change", app.error);
    for (const auto name : {"other"sv, "never"sv}) {
        expect(!host.invoke_command(name, app.rendered, changed, &app.error) &&
                   app.error == "command result does not record its handler running", name, app.error);
    }
    expect(!host.invoke_command("list", app.rendered, changed, &app.error) &&
               app.error == "command result is not a JSON object", "a result is an object", app.error);
    expect(!host.invoke_command("text", app.rendered, changed, &app.error) &&
               app.error == "JavaScript authoring bridge method did not return a string: invokeCommand",
           "a result is text", app.error);
    // A name is not cut at a NUL: that would run another command.
    app = App(R"JS(
      __vellum.hasCommand = (name) => name === "save";
      __vellum.invokeCommand = (name) => {
        show(name === "save" ? "saved" : name.length);
        return JSON.stringify({ ...JSON.parse(tree()), command: name, invocations: 1, changed: false });
      };
    )JS");
    expect(app.application->has_command("save\0x"sv, present, &app.error) && !present, "a NUL is part of a name");
    expect(app.application->invoke_command("save\0x"sv, app.rendered, changed, &app.error), "it arrives", app.error);
    app.shows("6", "whole");
}

void snapshots() {
    App app(R"JS(
      let state = "";
      handlers.state = (value) => { state = value; };
      __vellum.snapshotStateJSON = () => state;
    )JS");
    std::string output;
    const auto model = [&](std::string_view payload) {
        output.clear();
        return app.dispatch("state", payload) && app.application->snapshot_model(output, &app.error);
    };
    expect(model(R"("{\"protocol\":\"vellum.authoring-host.v1\",\"state\":{\"model\":{\"b\":1.5,\"a\":null}}}")") &&
               output == R"({"protocol":"vellum.authoring-host.v1","state":{"model":{"a":null,"b":1.5}}})",
           "a model is projected", output + app.error);
    expect(model(R"("{\"protocol\":\"other\"}")") && output == R"({"protocol":"other"})", "another protocol passes");
    expect(model("\"7\"") && output == "7", "any JSON passes", app.error);
    expect(!model("\"x\"") && app.error == "legacy state snapshot is not JSON", "other text does not", app.error);
    expect(!model(R"("{\"protocol\":\"vellum.authoring-host.v1\",\"state\":{}}")") &&
               app.error == "legacy state snapshot has no application model", "a model is required", app.error);
    expect(app.dispatch("state", R"("a\u0000b")") && app.application->snapshot_state(output, &app.error) &&
               output == "a\0b"sv, "a NUL is kept", app.error);
    app = App("__vellum.restoreStateJSON = (state) => { show(state.length); return tree(); };");
    expect(app.application->restore_state("\"a\0b\""sv, app.rendered, &app.error), "a NUL is restored", app.error);
    app.shows("5", "as part of the state");
}

}  // namespace

int main() {
    bundles();
    missing_features();
    payloads();
    timers();
    promises();
    exceptions();
    manual_clock();
    services();
    commands();
    snapshots();
    return ok ? 0 : 1;
}
