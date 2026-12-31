// The steps of a scenario, on whichever script engine and platform the host
// uses. CMake builds this file against each of them.
#include "grapheme.hpp"
#include "text_semantics.hpp"

#include <iostream>
#include <memory>
#include <string>
#include <string_view>

namespace {

using vellum::authoring::JsApplication;
using vellum::authoring::RenderedApplication;
namespace steps = vellum::app_host::text_semantics;

bool ok = true;

bool expect(bool condition, std::string_view message, std::string_view detail = {}) {
    if (!condition) {
        std::cerr << "FAILED: " << message << (detail.empty() ? "" : ": ") << detail << '\n';
        ok = false;
    }
    return condition;
}

// A field that keeps what it is told, and a log of every event it was sent.
constexpr std::string_view kField = R"JS(
const sorted = (value) => value && typeof value === "object"
  ? Object.fromEntries(Object.keys(value).sort().map((key) => [key, sorted(value[key])])) : value;
let log = [];
const events = ["change", "submit", "keyDown", "compositionStart", "compositionUpdate", "compositionEnd"]
  .filter((name) => !dropped.includes(name));
const tree = () => JSON.stringify({ protocol: "vellum.authoring-host.v1", tree: {
  type: "stack", id: "screen", style: { width: 200, height: 100 }, children: [
    ...(field ? [{ type: "text-input", id: "field", primitiveVersion: 1, placeholder: "", ...field,
      accessibilityLabel: "Title", children: [],
      events: Object.fromEntries(events.map((name) => [name, name])) }] : []),
    { type: "button", id: "press", events: { press: "press" }, children: [
      { type: "text-run", id: "press/run", text: "Press", children: [] }] },
    { type: "text", id: "log", children: [
      { type: "text-run", id: "log/run", text: log.join(" "), children: [] }] }] } });
globalThis.__vellum = {
  protocol: "vellum.authoring-host.v1",
  renderJSON: tree, pumpJSON: tree, isDirty: () => false,
  snapshotStateJSON: () => JSON.stringify(log.length),
  dispatchJSON(request) {
    const { action, payload } = JSON.parse(request);
    if (payload && payload.quiet) return tree();
    log.push(action + JSON.stringify(sorted(payload)));
    if (action === "keyDown" && field?.value === "leaves") field = null;
    if (field && action === "change") {
      const end = payload.value.length;
      field = { value: payload.value, selection: payload.selection ?? { start: end, end } };
    }
    return tree();
  },
};
)JS";

struct Field final {
    std::unique_ptr<JsApplication> application;
    RenderedApplication rendered;
    std::string error;

    /// `value` is a JavaScript string literal. `dropped` lists events it lacks.
    explicit Field(std::string_view value, std::size_t start = 0, std::size_t end = 0,
                   std::string_view dropped = "[]") {
        const std::string head = "const dropped = " + std::string(dropped) + "; let field = { value: " +
            std::string(value) + ", selection: { start: " + std::to_string(start) + ", end: " +
            std::to_string(end) + " } };";
        application = JsApplication::create(head + std::string(kField), &error);
        expect(application != nullptr && application->render(rendered, &error), "the field starts", error);
    }
    [[nodiscard]] std::string log() const {
        const auto* node = vellum::graphics::find_node(rendered.scene, "log");
        return node == nullptr ? std::string() : node->text;
    }
    [[nodiscard]] std::string value() const {
        const auto* input = steps::find_text_input(rendered, "field");
        return input == nullptr ? std::string("no field") : input->value;
    }
    bool input(std::string_view text) {
        return steps::input_node(*application, rendered, "field", text, "scenario", &error);
    }
    bool key(std::string_view name) {
        return steps::key_node(*application, rendered, "field", name, "scenario", &error);
    }
    bool compose(std::string_view text) {
        return steps::compose_node(*application, rendered, "field", text, &error);
    }
    void sent(bool step, std::string_view events, std::string_view message) const {
        expect(step && log() == events, message, log() + " | " + error);
    }
    void refused(bool step, std::string_view reason, std::string_view message) const {
        expect(!step && error.find(reason) != std::string::npos, message, error);
    }
};

void input() {
    Field field("''");
    field.sent(field.input("a\"\\/\n\xC3\xA9\xF0\x9F\x98\x80"),
               R"(change{"inputType":"scenario","value":"a\"\\/\n)" "\xC3\xA9\xF0\x9F\x98\x80" R"("})",
               "input sends the text");
    field.refused(field.input("\xFF"), "invalid UTF-8 or exceeds 64 KiB", "input refuses broken text");
    expect(field.input(std::string(64U * 1024U, 'x')), "input takes 64 KiB", field.error);
    field.refused(field.input(std::string(64U * 1024U + 1U, 'x')), "exceeds 64 KiB", "and no more");
    // Every quote takes two bytes in the event.
    field.refused(field.input(std::string(64U * 1024U, '"')), "within its bound", "an event has a bound too");
    field.refused(steps::input_node(*field.application, field.rendered, "press", "x", "scenario", &field.error),
                  "scenario input target is missing or not editable: press", "input needs a field");
}

void keys() {
    Field field("'ab'");
    field.sent(field.key("Enter"),
               R"(keyDown{"key":"Enter","repeat":false,"source":"scenario"} submit{"source":"scenario","value":"ab"})",
               "Enter submits the value");
    expect(field.key("Backspace") && field.value() == "a" && field.key("Backspace") &&
               field.key("Backspace") && field.value().empty(),
           "Backspace deletes until the field is empty", field.error);
    field.refused(field.key("F1"), "unsupported semantic key: F1", "an unknown key is refused");
    field.refused(steps::key_node(*field.application, field.rendered, "press", "Enter", "scenario", &field.error),
                  "not a text input: press", "a key needs a field");
    Field leaves("'leaves'");
    leaves.refused(leaves.key("Enter"), "removed its text input target", "a handler may remove the field");
    Field plain("'ab'", 0, 0, "['keyDown', 'submit']");
    plain.sent(plain.key("ArrowLeft") && plain.key("Delete"), "", "movement needs no handler");
    plain.refused(plain.key("Enter"), "no handler for semantic key: Enter", "Enter does");
}

void compositions() {
    // The selected character takes two UTF-16 units and four bytes.
    Field field("'a\\u{1F600}\\u00e9'", 1, 3);
    field.sent(field.compose("\xE6\x97\xA5\xE6\x9C\xAC"),
               "compositionStart{\"selection\":{\"end\":3,\"start\":1},\"text\":\"\",\"value\":\"a\xF0\x9F\x98\x80\xC3\xA9\"} "
               "compositionUpdate{\"selection\":{\"end\":3,\"start\":3},\"text\":\"\xE6\x97\xA5\xE6\x9C\xAC\",\"value\":\"a\xE6\x97\xA5\xE6\x9C\xAC\xC3\xA9\"} "
               "change{\"inputType\":\"insertCompositionText\",\"selection\":{\"end\":3,\"start\":3},\"value\":\"a\xE6\x97\xA5\xE6\x9C\xAC\xC3\xA9\"} "
               "compositionEnd{\"selection\":{\"end\":3,\"start\":3},\"text\":\"\xE6\x97\xA5\xE6\x9C\xAC\",\"value\":\"a\xE6\x97\xA5\xE6\x9C\xAC\xC3\xA9\"}",
               "a composition replaces the selection");
    Field end("'ab'", 2, 2);
    expect(end.compose("\xF0\x9F\x98\x80") && end.value() == "ab\xF0\x9F\x98\x80", "or adds at the end", end.error);
    end.refused(end.compose("\xC3"), "invalid UTF-8 or selection", "broken text is refused");
    for (const auto& [from, to] : {std::pair{2U, 3U}, std::pair{1U, 2U}}) {
        Field split("'a\\u{1F600}b'", from, to);
        expect(!split.compose("x") && split.log().empty(), "half a character cannot be replaced", split.log());
    }
    Field partial("''", 0, 0, "['compositionUpdate']");
    partial.refused(partial.compose("x"), "lacks the complete IME contract: field", "all four events are needed");
}

void assertions() {
    Field field("'ab'");
    const auto accessible = [&](std::string_view expected) {
        return steps::assert_accessibility_node(field.rendered, "field", expected, &field.error);
    };
    expect(accessible(R"({"label":"Title","role":"text-field"})") && accessible("{}"),
           "a field is described", field.error);
    field.refused(accessible(R"({"label":"title"})"), "role=text-field label=Title", "a wrong label is named");
    field.refused(accessible(R"({"role":null})"), "mismatch for field", "a value that is not text never matches");
    const Field empty("''");
    expect(!steps::assert_accessibility_node(empty.rendered, "field", R"({"value":null})", nullptr),
           "not even an empty one");
    for (const auto* text : {"[]", "{", "\"label\""}) {
        field.refused(accessible(text), "must be a JSON object", "an assertion is an object");
    }
    field.refused(steps::assert_accessibility_node(field.rendered, "none", "{}", &field.error),
                  "accessibility target is missing: none", "a missing node is named");
    expect(steps::assert_node_text(field.rendered, "press", "Press", &field.error), "text is found", field.error);
    field.refused(steps::assert_node_text(field.rendered, "press", "Other", &field.error),
                  "text assertion failed for press: Press", "other text is not");
    field.refused(steps::assert_node_text(field.rendered, "none", "", &field.error), "missing: none",
                  "nor is a missing node");
    expect(steps::focus_node(field.rendered, "field", &field.error), "a field takes focus", field.error);
    field.refused(steps::focus_node(field.rendered, "press", &field.error), "not editable: press",
                  "a button does not");
}

void presses() {
    Field field("''");
    const auto touch = [&](std::string_view node, std::string_view event) {
        return steps::touch_node(*field.application, field.rendered, node, event, &field.error);
    };
    field.sent(steps::press_node(*field.application, field.rendered, "press", &field.error) &&
                   touch("press", R"({"x":1.5})"),
               R"(press{"pointerType":"automation"} press{"x":1.5})", "a press and a touch arrive");
    field.refused(touch("press", R"({"quiet":true})"), "did not change application state: press",
                  "a touch without effect is refused");
    field.refused(touch("field", "{}"), "touch target is missing or not pressable: field", "a touch needs a target");
    field.refused(steps::press_node(*field.application, field.rendered, "none", &field.error),
                  "press target is missing or not pressable: none", "and so does a press");
}

void graphemes() {
    // What precedes the last character, and that character.
    const std::pair<std::string_view, std::string_view> texts[] = {
        {"", ""}, {"", "a"}, {"a", "b"}, {"a", "e\xCC\x81"}, {"a", "\xC3\xA9"},
        {"x", "\xF0\x9F\x91\x8D\xF0\x9F\x8F\xBD"},                              // skin tone
        {"x", "\xF0\x9F\x91\xA9\xE2\x80\x8D\xF0\x9F\x92\xBB"},                  // joined emoji
        {"\xF0\x9F\x87\xA9\xF0\x9F\x87\xAA", "\xF0\x9F\x87\xAB\xF0\x9F\x87\xB7"},  // two flags
        {"1", "1\xEF\xB8\x8F\xE2\x83\xA3"},                                    // keycap
        {"\xED\x95\x9C", "\xEA\xB8\x80"},                                      // Hangul syllables
    };
    for (const auto& [before, last] : texts) {
        expect(vellum::app_host::last_grapheme_start(std::string(before) + std::string(last)) == before.size(),
               "Backspace deletes one whole character", last);
    }
}

}  // namespace

int main() {
    input();
    keys();
    compositions();
    assertions();
    presses();
    graphemes();
    return ok ? 0 : 1;
}
