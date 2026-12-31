// What a click, a key, typed text and time do to an application in a window,
// without the window.
#include "window_session.hpp"

#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <memory>
#include <string>
#include <string_view>

namespace {

namespace host = vellum::app_host;
using vellum::graphics::PointerModifiers;

bool ok = true;

bool expect(bool condition, std::string_view message, std::string_view detail = {}) {
    if (!condition) {
        std::cerr << "FAILED: " << message << (detail.empty() ? "" : ": ") << detail << '\n';
        ok = false;
    }
    return condition;
}

// Two fields, a pad and a button in a column of 20 pixel rows, and a cover drawn
// over the second field. The last row logs every event with the parts of its
// payload that matter here.
constexpr std::string_view kBundle = R"JS(
let log = [];
let fields = { one: { value: "ab", start: 1, end: 1 }, two: { value: "", start: 0, end: 0 } };
const say = (name, payload) => {
  const s = payload.selection;
  log.push([name, payload.key, payload.text, payload.value, payload.inputType,
    s && `${s.start}-${s.end}`].filter((item) => item !== undefined).join("|"));
};
const events = (id, names) => Object.fromEntries(names.map((name) => [name, `${id}:${name}`]));
const field = (id) => ({ type: "text-input", id, primitiveVersion: 1, placeholder: "",
  value: fields[id].value, selection: { start: fields[id].start, end: fields[id].end },
  style: { width: 100, height: 20 }, children: [], events: events(id,
    ["change", "submit", "selectionChange", "compositionStart", "compositionUpdate", "compositionEnd"]) });
const box = (id, names, style) => ({ type: "stack", id, children: [], events: events(id, names),
  style: { width: 100, height: 20, backgroundColor: "#0000FF", ...style } });
const tree = () => JSON.stringify({ protocol: "vellum.authoring-host.v1", tree: {
  type: "stack", id: "screen", style: { width: 200, height: 200 },
  events: { keyDown: "keyDown", keyUp: "keyUp" }, children: [
    field("one"), field("two"),
    box("pad", ["press", "release", "click", "drag", "cancel", "hoverEnter", "hoverLeave", "wheel"]),
    box("broken", ["press"]),
    box("cover", ["press"], { transform: "translate(0px, -60px)" }),
    { type: "text", id: "log", children: [
      { type: "text-run", id: "log/run", text: log.join(" "), children: [] }] }] } });
let dirty = false;
setTimeout(() => { log.push("timer"); dirty = true; }, 50);
globalThis.__vellum = {
  protocol: "vellum.authoring-host.v1",
  renderJSON: tree, pumpJSON() { dirty = false; return tree(); }, isDirty: () => dirty,
  snapshotStateJSON: () => JSON.stringify(log),
  restoreStateJSON(saved) { log = JSON.parse(saved); return tree(); },
  dispatchJSON(request) {
    const { action, payload } = JSON.parse(request);
    if (action === "broken:press") throw new Error("broken press");
    say(action.replace("one:", ""), payload);
    const [id, name] = action.split(":");
    if (name === "change") {
      // An application may change what was typed, and then it places the cursor.
      const value = payload.value.replace("#", "<hash>");
      const end = value.length;
      fields[id] = value === payload.value ? { value, ...payload.selection } : { value, start: end, end };
    }
    if (name === "submit") fields[id] = { value: "done", start: 1, end: 3 };
    return tree();
  },
};
)JS";

struct App final {
    std::string error;
    std::unique_ptr<host::WindowSession> session;
    std::size_t seen = 0;

    explicit App(const std::filesystem::path& state = {}) {
        session = host::WindowSession::create(kBundle, {}, {}, state, &error);
        if (!expect(session != nullptr, "the session starts", error)) std::exit(1);
    }
    [[nodiscard]] std::string log() const {
        const auto* node = vellum::graphics::find_node(session->rendered().scene, "log");
        return node == nullptr ? std::string() : node->text;
    }
    /// Checks the events since the last call.
    void sent(bool step, std::string_view events, std::string_view message) {
        std::string fresh = log().substr(seen);
        seen += fresh.size();
        if (fresh.starts_with(' ')) fresh.erase(0, 1);
        expect(step && fresh == events, message, fresh + " / " + error);
    }
    bool down(float x, float y) { return session->pointer_down({x, y}, {}, &error); }
    bool up(float x, float y) { return session->pointer_up({x, y}, {}, &error); }
    bool move(float x, float y) { return session->pointer_move({x, y}, {}, &error); }
    bool key(std::string name, std::uint32_t code = 1, bool repeat = false,
             PointerModifiers held = {}) {
        return session->key_down({code, std::move(name), held, repeat}, &error);
    }
    bool type(std::string_view text) { return session->insert_text(text, &error); }
    bool compose(std::string_view text, std::size_t cursor) {
        return session->compose(text, cursor, &error);
    }
    [[nodiscard]] std::string field() const {
        const auto* input = session->focused_input();
        return input == nullptr ? "none" : input->node_id + "=" + input->value + "@" +
            std::to_string(session->selection_start()) + "-" + std::to_string(session->selection_end());
    }
    void shows(std::string_view expected, std::string_view message) const {
        expect(field() == expected, message, field());
    }
};

void pointer() {
    App app;
    app.sent(app.down(10, 10) && app.up(10, 10), "", "a click on a field sends nothing");
    app.shows("one=ab@1-1", "and focuses it where the application put the cursor");
    app.sent(app.down(10, 30) && app.up(10, 30), "cover:press", "a covered field does not get the click");
    app.shows("none", "nor the focus, and the old field loses it");
    app.sent(app.move(10, 50) && app.down(10, 50) && app.move(300, 50) && app.up(300, 50),
             "pad:hoverEnter pad:press pad:drag pad:release pad:hoverLeave", "a drag keeps its target");
    app.sent(app.down(10, 50) && app.session->pointer_leave(&app.error) && app.up(10, 50),
             "pad:hoverEnter pad:press pad:release pad:click", "leaving the window does not end a press");
    app.sent(app.down(10, 50) && app.session->focus_lost(&app.error) && app.up(10, 50),
             "pad:press pad:cancel", "losing the window does");
    app.sent(app.session->pointer_wheel({10, 50}, {0, 5}, {}, &app.error), "pad:wheel", "the wheel scrolls");
    app.sent(app.session->pointer_leave(&app.error), "pad:hoverLeave", "leaving ends the hover");
    expect(!app.down(10, 70) && app.error.find("broken press") != std::string::npos,
           "a failing action is reported", app.error);
    app.error.clear();
    app.sent(app.up(10, 70) && app.down(10, 50) && app.up(10, 50),
             "pad:hoverEnter pad:press pad:release pad:click", "and the application goes on");
}

void typing() {
    App app;
    app.sent(app.type("x"), "", "text without a focused field is dropped");
    expect(app.down(10, 10) && app.up(10, 10), "the field is focused", app.error);
    app.sent(app.type("\xF0\x9F\x98\x80"),
             "change|a\xF0\x9F\x98\x80" "b|insertText|3-3 selectionChange|3-3", "typing counts UTF-16 units");
    app.sent(app.key("ArrowLeft") && app.key("ArrowLeft") && app.key("ArrowLeft"),
             "selectionChange|1-1 selectionChange|0-0 selectionChange|0-0", "left goes by characters");
    app.sent(app.key("ArrowRight") && app.key("Delete"),
             "selectionChange|1-1 change|ab|insertText|1-1 selectionChange|1-1", "Delete takes a whole character");
    app.sent(app.key("End") && app.key("Backspace", 1, true) && app.key("Delete"),
             "selectionChange|2-2 change|a|insertText|1-1 selectionChange|1-1", "so does a held Backspace");
    app.sent(app.key("Home") && app.key("Backspace"), "selectionChange|0-0", "nothing is before the start");
    app.sent(app.type("e\xCC\x81") && app.key("ArrowLeft") && app.key("Delete"),
             "change|e\xCC\x81" "a|insertText|2-2 selectionChange|2-2 selectionChange|0-0 "
             "change|a|insertText|0-0 selectionChange|0-0", "an accent goes with its letter");
    app.sent(app.type("#"), "change|#a|insertText|1-1 selectionChange|7-7", "the application changes the text");
    app.shows("one=<hash>a@7-7", "and the cursor follows it");
    app.sent(app.key("z") && app.key("Escape") && app.key("Tab"), "", "a letter key types nothing itself");
    app.sent(app.key("Enter") && app.key("ArrowLeft") && app.key("Enter") && app.key("ArrowRight"),
             "submit|<hash>a selectionChange|1-1 submit|done selectionChange|3-3", "an arrow leaves a selection");
    app.sent(app.key("Enter") && app.key("Backspace") && app.key("Enter") && app.type("n"),
             "submit|done change|de|insertText|1-1 selectionChange|1-1 submit|de "
             "change|dne|insertText|2-2 selectionChange|2-2", "Backspace and text replace it");
    expect(app.type("\xFF") && app.type(""), "broken text is dropped", app.error);
    app.sent(app.type(std::string(70U * 1024U, 'x')) || true, "", "too much text is refused");
    app.shows("one=dne@2-2", "and changes nothing");
}

void composition() {
    App app;
    expect(app.down(10, 10) && app.up(10, 10), "the field is focused", app.error);
    app.sent(app.compose("k", 1) && app.compose("\xE3\x81\x8B\xE3\x81\xAA", 1),
             "compositionStart||ab|1-1 change|akb|insertCompositionText|2-2 compositionUpdate|k|akb|2-2 "
             "change|a\xE3\x81\x8B\xE3\x81\xAA" "b|insertCompositionText|2-2 "
             "compositionUpdate|\xE3\x81\x8B\xE3\x81\xAA|a\xE3\x81\x8B\xE3\x81\xAA" "b|2-2",
             "a composition replaces itself");
    // Input methods clear the composition and then type the result.
    app.sent(app.compose("", 0) && app.type("\xE4\xBB\xAE"),
             "change|ab|insertCompositionText|1-1 compositionUpdate||ab|1-1 "
             "change|a\xE4\xBB\xAE" "b|insertCompositionText|2-2 compositionEnd|\xE4\xBB\xAE|a\xE4\xBB\xAE" "b|2-2 "
             "selectionChange|2-2", "the result ends it once");
    expect(app.compose("x", 1) && app.compose("", 0) && app.session->composing(), "one is cleared", app.error);
    expect(app.session->advance(1, &app.error) && !app.session->composing(), "and is over a moment later", app.error);
    app.shows("one=a\xE4\xBB\xAE" "b@2-2", "leaving the text as it was");
    expect(app.compose("y", 1) && app.session->focus_lost(&app.error) && !app.session->composing(),
           "losing the window ends one", app.error);
    app.shows("one=a\xE4\xBB\xAEyb@3-3", "with what was shown");
    app.seen = app.log().size();
    app.sent(app.compose("#", 1) && app.type("z"),
             "compositionStart||a\xE4\xBB\xAEyb|3-3 change|a\xE4\xBB\xAEy#b|insertCompositionText|4-4 "
             "compositionUpdate|#|a\xE4\xBB\xAEy#b|4-4 change|a\xE4\xBB\xAEy<hash>bz|insertText|11-11 "
             "selectionChange|11-11", "text the application changed is no longer a composition");
}

void keys() {
    App app;
    app.sent(app.key("a", 4) && app.key("a", 4, true) && app.key("b", 5) &&
                 app.session->key_up(4, &app.error) && app.session->key_up(4, &app.error),
             "keyDown|a keyDown|b keyUp|a", "a held key is sent once");
    app.sent(app.session->focus_lost(&app.error), "keyUp|b", "losing the window lets it go");
    app.sent(app.session->key_up(5, &app.error), "", "once");
    app.sent(app.key("c", 6, false, {.control = true}) && app.key("Enter", 7), "", "shortcuts are not keys");
    app.sent(app.key("d", 8) && app.down(10, 10), "keyDown|d keyUp|d", "a field takes the keyboard over");
}

void time() {
    App app;
    expect(app.session->take_changed() && !app.session->take_changed(), "the first frame is new");
    app.sent(app.session->advance(49, &app.error), "", "a timer waits");
    expect(!app.session->take_changed(), "and nothing is drawn for it");
    app.sent(app.session->advance(1, &app.error), "timer", "until its time");
    expect(app.session->take_changed(), "which is drawn");
}

void state() {
    const auto file = std::filesystem::temp_directory_path() / "vellum-window-session-state.json";
    std::filesystem::remove(file);
    { App app(file); app.sent(app.down(10, 50), "pad:hoverEnter pad:press", "an event is kept"); }
    { App app(file); expect(app.log() == "pad:hoverEnter pad:press", "for the next start", app.log()); }
    std::ofstream(file) << "broken";
    std::string error;
    expect(host::WindowSession::create(kBundle, {}, {}, file, &error) == nullptr && !error.empty(),
           "a broken state file stops the start");
    std::filesystem::remove(file);
}

}  // namespace

int main() {
    pointer();
    typing();
    composition();
    keys();
    time();
    state();
    return ok ? 0 : 1;
}
