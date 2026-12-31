// DOM listeners for one canvas. Policy is in input_router.cpp; this file only
// translates events and does what the browser requires in return.

#include "input_web.hpp"

#include <vellum/view/text_editor.hpp>

#include <emscripten/em_js.h>
#include <emscripten/emscripten.h>

#include <cstdlib>
#include <optional>

namespace vellum::view::web {

struct WebInputListeners::State {
    View& root;
    WebInputRouter& router;
    std::function<RootPlacement()> placement;
    std::function<void(CanvasBox)> resized;
    HoverCursorTracker cursor;
    std::string selector;
    CanvasBox box;
    std::shared_ptr<bool> alive = std::make_shared<bool>(true);

    /// Asks the host, which may take the listeners down: then there is none.
    std::optional<RootPlacement> placed() const {
        const auto still = alive;
        const auto ask = placement;
        const RootPlacement at = ask();
        return *still ? std::optional(at) : std::nullopt;
    }
    /// From a fraction of the canvas box, which holds under a CSS transform
    /// that only moves and scales.
    std::optional<Point> to_root(float u, float v) const {
        const auto at = placed();
        if (!at)
            return std::nullopt;
        return Point{(u * box.width - at->left) / at->scale,
                     (v * box.height - at->top) / at->scale};
    }
    void sync();
};

} // namespace vellum::view::web

using Listeners = vellum::view::web::WebInputListeners::State;

// clang-format off
EM_JS(float, vellum_canvas_measure, (const char* selector, int what), {
    if (what === 2) return window.devicePixelRatio || 1;
    var canvas = specialHTMLTargets[UTF8ToString(selector)] || document.querySelector(UTF8ToString(selector));
    if (!canvas) return 0;
    // It has no box while it or a parent is hidden, and the computed size is
    // then the declared one. Otherwise that is the laid out size with its
    // fraction, before any transform.
    if (!canvas.getClientRects().length) return 0;
    var style = getComputedStyle(canvas);
    if (style.visibility !== "visible" || canvas.checkVisibility?.() === false) return 0;
    return parseFloat(what ? style.height : style.width) || 0;
});

// Inline styles a host sets on a page's element. Each is remembered as the page
// had it, with its priority, and given back unless the page has changed it since.
EM_JS(void, vellum_styles_install, (), {
    if (Module["vellumStyles"]) return;
    Module["vellumStyles"] = (element) => {
        var kept = new Map();
        var style = element.style;
        var read = (name) => [style.getPropertyValue(name), style.getPropertyPriority(name)];
        var ours = (name) => kept.has(name) && String(kept.get(name).ours) === String(read(name));
        var restore = (name) => {
            if (ours(name)) style.setProperty(name, ...kept.get(name).had);
            kept.delete(name);
        };
        return {
            restore,
            restoreAll: () => { for (var name of [...kept.keys()]) restore(name); },
            set: (name, value, priority = "") => {
                var had = ours(name) ? kept.get(name).had : read(name);
                style.setProperty(name, value, priority);
                kept.set(name, { had, ours: read(name) });
            },
        };
    };
});

EM_JS(void, vellum_input_install, (Listeners* self, const char* selector), {
    var canvas = specialHTMLTargets[UTF8ToString(selector)] || document.querySelector(UTF8ToString(selector));
    if (!canvas) return;
    var all = Module["vellumInput"] || (Module["vellumInput"] = new Map());
    var stop = new AbortController();
    var field = document.createElement("textarea");
    var state = { canvas, field, stop, composing: false, moving: false,
        updating: false, restart: false, styles: Module["vellumStyles"](canvas) };
    all.set(self, state);

    // A press on a control must not pan the page, select its text or raise a
    // callout. A page that wants touches along one axis to scroll it says so
    // with its own touch-action.
    if (getComputedStyle(canvas).touchAction === "auto") state.styles.set("touch-action", "none");
    state.styles.set("userSelect" in canvas.style ? "user-select" : "-webkit-user-select", "none");
    state.styles.set("-webkit-touch-callout", "none");
    state.ownTab = !canvas.hasAttribute("tabindex");
    if (state.ownTab) canvas.tabIndex = 0;
    state.tab = canvas.tabIndex;
    var pannable = () => getComputedStyle(canvas).touchAction !== "none";

    // 16px keeps iOS from zooming the page when the field takes focus.
    field.style.cssText = "position:fixed;width:1px;height:1px;padding:0;border:0;margin:0;" +
        "opacity:0;resize:none;overflow:hidden;white-space:pre;pointer-events:none;font-size:16px";
    field.tabIndex = -1;
    field.spellcheck = false;
    for (var name of ["autocomplete", "autocorrect", "autocapitalize"]) field.setAttribute(name, "off");
    field.setAttribute("aria-hidden", "true");
    canvas.after(field);

    var apple = /Mac|iPhone|iPad/.test(navigator.platform);
    // Windows reports AltGr, which types characters such as @, as Control and
    // Alt together. Passed on, they would make a shortcut of the character. On
    // an Apple device Firefox reports the Option key as AltGr too.
    var held = (e) => {
        var typing = !apple && e.getModifierState("AltGraph");
        return (e.shiftKey ? 1 : 0) | (e.ctrlKey && !typing ? 2 : 0) |
               (e.altKey && !typing ? 4 : 0) | (e.metaKey ? 8 : 0) | (apple ? 16 : 0);
    };
    var at = (e) => {
        var box = canvas.getBoundingClientRect();
        return [(e.clientX - box.left) / box.width, (e.clientY - box.top) / box.height];
    };
    var on = (target, type, handler) =>
        target.addEventListener(type, handler, { signal: stop.signal, passive: false });
    var cancel = (e) => e.preventDefault();

    // A canvas that is shown again gets events before the observer reports its
    // box. The new size may take the host down, and then there is no one to tell.
    var ready = () => {
        if (!state.shown) resized();
        return !stop.signal.aborted;
    };
    var pointer = (phase) => (e) => ready() && _vellum_input_pointer(self, phase, ...at(e),
        e.button, e.buttons, e.isPrimary ? 0 : e.pointerId,
        e.pointerType === "touch" ? 1 : e.pointerType === "pen" ? 2 : 0,
        e.pressure, held(e), e.timeStamp);
    var down = pointer(0);
    var up = pointer(2);
    var lost = pointer(3);
    var pressed = new Set();
    on(canvas, "pointerdown", (e) => {
        // The browser decides whether a touch on a pannable canvas scrolls; it
        // cannot once the touch is captured or prevented.
        var ours = e.pointerType !== "touch" || !pannable();
        // Capture keeps a drag coming after it leaves the canvas. It throws for
        // a pointer that is already gone.
        if (ours) try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
        if (document.activeElement !== field) canvas.focus({ preventScroll: true });
        // A focus handler of the page may have taken the host down.
        if (stop.signal.aborted) return;
        pressed.add(e.pointerId);
        down(e);
        if (ours) e.preventDefault();
    });
    on(canvas, "pointermove", pointer(1));
    on(canvas, "pointerup", (e) => {
        pressed.delete(e.pointerId);
        up(e);
    });
    // Capture also ends after a release, which leaves nothing to cancel. Lost
    // before one, no release may ever come.
    for (var end of ["pointercancel", "lostpointercapture"]) on(canvas, end, (e) => {
        if (pressed.delete(e.pointerId)) lost(e);
    });
    on(canvas, "pointerleave", pointer(4));
    // The browser moves focus on mousedown, which would undo the choice between
    // the canvas and the text field made on pointerdown.
    for (var type of ["mousedown", "contextmenu", "selectstart", "dblclick"]) on(canvas, type, cancel);
    on(canvas, "wheel", (e) => {
        var keep = !pannable();
        if (ready()) _vellum_input_wheel(self, ...at(e), e.deltaX, e.deltaY, e.deltaMode, held(e));
        if (keep) e.preventDefault();
    });

    // Copied into memory that the function given it frees.
    var string = (text) => {
        var size = lengthBytesUTF8(text) + 1;
        var copy = _vellum_input_buffer(size);
        stringToUTF8(text, copy, size);
        return copy;
    };
    var key = (name, isDown, repeat, modifiers) =>
        _vellum_input_key(self, string(name), isDown, repeat, modifiers);
    var pasting = 0;
    for (var target of [canvas, field]) {
        for (var direction of ["keydown", "keyup"]) on(target, direction, (e) => {
            // The input method has the key. Safari reports the one that ends a
            // composition after it, with only the old key code to tell.
            if (e.isComposing || e.keyCode === 229) return;
            var isDown = e.type === "keydown";
            // A paste event would have come by now, and there may be none.
            if (!isDown) pasting = 0;
            // The text arrives with the paste event, which comes after this one.
            if (isDown && e.target === field && e.key.toLowerCase() === "v" &&
                held(e) & (apple ? 8 : 2)) {
                pasting = held(e);
                return;
            }
            if (key(e.key, isDown, e.repeat, held(e))) e.preventDefault();
        });
        on(target, "focus", () => {
            // Shift-Tab from the field must reach what is before the canvas. The
            // canvas would hand the focus straight back.
            canvas.tabIndex = target === field ? -1 : state.tab;
            _vellum_input_sync(self);
        });
        on(target, "blur", (e) => {
            canvas.tabIndex = state.tab;
            pasting = 0;
            if (!state.moving && e.relatedTarget !== canvas && e.relatedTarget !== field)
                _vellum_input_blur(self);
        });
    }
    // clipboard_web.cpp has read this event's text by now: its listener is on the
    // document, in the capture phase. The editor takes the text from there when
    // it gets the shortcut, so sending it as input too would paste it twice.
    on(field, "paste", (e) => {
        e.preventDefault();
        var modifiers = pasting || (apple ? 8 | 16 : 2);
        pasting = 0;
        key("v", true, false, modifiers);
    });

    // Every event sends the text there is and empties the field, except during
    // a composition, which the input method edits in place.
    on(field, "input", () => {
        if (state.composing) {
            if (state.restart) _vellum_input_sync(self);
            return;
        }
        if (!field.value) return;
        var text = field.value;
        field.value = "";
        _vellum_input_text(self, 0, string(text));
    });
    on(field, "compositionstart", () => {
        state.composing = true;
        _vellum_input_text(self, 1, 0);
    });
    on(field, "compositionupdate", (e) => {
        state.updating = true;
        _vellum_input_text(self, 2, string(e.data || ""));
        state.updating = false;
    });
    on(field, "compositionend", (e) => {
        state.composing = state.restart = false;
        field.value = "";
        _vellum_input_text(self, 3, string(e.data || ""));
    });

    // Nothing reports that a canvas with a box becomes visible, so ask until then.
    var asking;
    var resized = state.measure = () => {
        clearTimeout(asking);
        state.shown = _vellum_input_resized(self);
        if (!state.shown && !stop.signal.aborted && canvas.offsetWidth)
            asking = setTimeout(resized, 100);
    };
    var observer = new ResizeObserver(resized);
    stop.signal.addEventListener("abort", () => { observer.disconnect(); clearTimeout(asking); });
    on(window, "resize", resized);
    // Moving to another screen may change the device pixels and nothing else.
    try {
        observer.observe(canvas, { box: "device-pixel-content-box" });
    } catch (_) {
        // A browser without that box. A media query says when the ratio leaves
        // the one it names, so each change needs a new query.
        observer.observe(canvas);
        var watch = () => {
            var query = matchMedia("(resolution: " + devicePixelRatio + "dppx)");
            query.addEventListener("change", () => {
                watch();
                resized();
            }, { once: true, signal: stop.signal });
        };
        watch();
    }
});

EM_JS(void, vellum_input_remove, (Listeners* self), {
    var all = Module["vellumInput"];
    var state = all && all.get(self);
    if (!state) return;
    all.delete(self);
    state.stop.abort();
    // The field's blur, which no longer arrives, would have restored it.
    state.canvas.tabIndex = state.tab;
    if (document.activeElement === state.field) state.canvas.focus({ preventScroll: true });
    state.field.remove();
    // The canvas gets back what it had, except where the page changed it since.
    if (state.ownTab) state.canvas.removeAttribute("tabindex");
    state.styles.restoreAll();
});

// The field takes the keyboard only from the canvas, never from the page.
EM_JS(void, vellum_input_field, (Listeners* self, int wanted, int restart, float u, float v, float height), {
    var all = Module["vellumInput"];
    var state = all && all.get(self);
    if (!state) return;
    var canvas = state.canvas;
    var field = state.field;
    if (wanted) {
        var box = canvas.getBoundingClientRect();
        field.style.left = box.left + u * box.width + "px";
        field.style.top = box.top + v * box.height + "px";
        field.style.height = Math.max(1, height * box.height) + "px";
    }
    var focused = document.activeElement;
    if ((focused !== canvas && focused !== field) || state.moving) return;
    // The browser goes on with its composition after an update event, whatever
    // the focus did in it. The input event that follows is the time to stop it.
    if (restart) state.restart = true;
    if (state.restart && state.updating) return;
    state.moving = true;
    if (state.restart && focused === field) field.blur();
    state.restart = false;
    if (state.stop.signal.aborted) return;
    var target = wanted ? field : canvas;
    if (document.activeElement !== target) target.focus({ preventScroll: true });
    state.moving = false;
});

EM_JS(void, vellum_input_cursor, (Listeners* self, const char* name), {
    var all = Module["vellumInput"];
    var state = all && all.get(self);
    if (state) state.styles.set("cursor", UTF8ToString(name));
});

EM_JS(void, vellum_input_measure, (Listeners* self), { Module["vellumInput"]?.get(self)?.measure(); });
EM_JS(void, vellum_input_leave, (Listeners* self), { Module["vellumInput"]?.get(self)?.field.blur(); });

EM_JS_DEPS(vellum_input, "$specialHTMLTargets,$UTF8ToString,$lengthBytesUTF8,$stringToUTF8");
// clang-format on

namespace vellum::view::web {
namespace {

const char* css_cursor(View::CursorStyle style) {
    switch (style) {
        case View::CursorStyle::default_: return "default";
        case View::CursorStyle::pointer: return "pointer";
        case View::CursorStyle::crosshair: return "crosshair";
        case View::CursorStyle::text: return "text";
        case View::CursorStyle::grab: return "grab";
        case View::CursorStyle::grabbing: return "grabbing";
        case View::CursorStyle::not_allowed: return "not-allowed";
        case View::CursorStyle::invisible: return "none";
        case View::CursorStyle::horizontal_resize: return "ew-resize";
        case View::CursorStyle::vertical_resize: return "ns-resize";
        case View::CursorStyle::top_left_resize:
        case View::CursorStyle::bottom_right_resize: return "nwse-resize";
        case View::CursorStyle::top_right_resize:
        case View::CursorStyle::bottom_left_resize: return "nesw-resize";
        case View::CursorStyle::multi_directional_resize: return "move";
        case View::CursorStyle::alias: return "alias";
        case View::CursorStyle::copy: return "copy";
        case View::CursorStyle::zoom_in: return "zoom-in";
        case View::CursorStyle::zoom_out: return "zoom-out";
        case View::CursorStyle::context_menu: return "context-menu";
    }
    return "default";
}

uint16_t modifiers_from(int bits) {
    return modifier_flags(bits & 1, bits & 2, bits & 4, bits & 8, bits & 16);
}

MouseButton button_from(int button) {
    switch (button) {
        case 0: return MouseButton::left;
        case 1: return MouseButton::middle;
        case 2: return MouseButton::right;
        default: return MouseButton::none;
    }
}

/// Takes over a string from vellum_input_buffer.
std::string take(char* text) {
    std::string result = text ? text : "";
    std::free(text);
    return result;
}

} // namespace

CanvasBox measure_canvas(const std::string& selector) {
    const char* name = selector.c_str();
    return {vellum_canvas_measure(name, 0), vellum_canvas_measure(name, 1),
            vellum_canvas_measure(name, 2)};
}

void install_style_claims() { vellum_styles_install(); }

void WebInputListeners::State::sync() {
    const auto target = router.text_target();
    float u = 0, v = 0, height = 0;
    if (target.view && box.width > 0 && box.height > 0) {
        Rect caret{0, 0, 1, target.view->bounds().height};
        if (const auto* editor = dynamic_cast<const TextEditor*>(target.view))
            caret = editor->caret_rect();
        for (const View* view = target.view; view; view = view->parent()) {
            caret.x += view->bounds().x;
            caret.y += view->bounds().y;
        }
        const auto at = placed();
        if (!at)
            return;
        u = (caret.x * at->scale + at->left) / box.width;
        v = (caret.y * at->scale + at->top) / box.height;
        height = caret.height * at->scale / box.height;
    }
    const auto still = alive;
    vellum_input_field(this, target.view != nullptr, target.composition_ended, u, v, height);
    if (!*still) return;
    if (const auto style = cursor.poll(root))
        vellum_input_cursor(this, css_cursor(*style));
}

WebInputListeners::WebInputListeners(const std::string& selector, View& root,
                                     WebInputRouter& router,
                                     std::function<RootPlacement()> placement,
                                     std::function<void(CanvasBox)> resized)
    : state_(new State{root, router, std::move(placement), std::move(resized)}) {
    state_->box = measure_canvas(selector);
    state_->selector = selector;
    install_style_claims();
    vellum_input_install(state_.get(), selector.c_str());
}

WebInputListeners::~WebInputListeners() {
    *state_->alive = false;
    vellum_input_remove(state_.get());
}

void WebInputListeners::sync() { state_->sync(); }
void WebInputListeners::measure() { vellum_input_measure(state_.get()); }
void WebInputListeners::leave() { vellum_input_leave(state_.get()); }

} // namespace vellum::view::web

// Called by the listeners above. A callback of a view or the host may destroy the
// listeners: nothing of `self` is touched after one unless it is alive.
extern "C" {

EMSCRIPTEN_KEEPALIVE char* vellum_input_buffer(int size) {
    return static_cast<char*>(std::malloc(static_cast<std::size_t>(size)));
}

EMSCRIPTEN_KEEPALIVE void vellum_input_pointer(Listeners* self, int phase, float u, float v,
                                               int button, int buttons, int id, int type,
                                               float pressure, int modifiers, double time_ms) {
    using namespace vellum::view;
    using namespace vellum::view::web;
    const auto position = self->to_root(u, v);
    if (!position)
        return;
    PointerInput input;
    input.position = *position;
    input.pointer.type = type == 1   ? PointerType::touch
                         : type == 2 ? PointerType::pen
                                     : PointerType::mouse;
    input.pointer.pointer_id = id;
    input.pointer.pressure = pressure;
    input.button = button_from(button);
    input.held = static_cast<std::uint8_t>(buttons);
    input.modifiers = modifiers_from(modifiers);
    input.time_ms = time_ms;

    if (phase == 4 || phase == 3)
        self->cursor.clear_pointer();
    else if (input.pointer.type != PointerType::touch)
        self->cursor.set_pointer(input.position);

    const auto alive = self->alive;
    switch (phase) {
        case 0: self->router.pointer_down(input); break;
        case 1: self->router.pointer_move(input); break;
        case 2: self->router.pointer_up(input); break;
        case 3: self->router.pointer_cancel(input); break;
        default: self->router.pointer_leave(); break;
    }
    if (*alive) self->sync();
}

EMSCRIPTEN_KEEPALIVE void vellum_input_wheel(Listeners* self, float u, float v, float dx, float dy,
                                             int mode, int modifiers) {
    using namespace vellum::view::web;
    const auto position = self->to_root(u, v);
    if (!position)
        return;
    const auto alive = self->alive;
    self->router.wheel(*position, wheel_pixels(dx, mode, self->box.height),
                       wheel_pixels(dy, mode, self->box.height), modifiers_from(modifiers));
    if (*alive) self->sync();
}

/// Whether the browser must not act on the key as well.
EMSCRIPTEN_KEEPALIVE bool vellum_input_key(Listeners* self, char* name, int is_down, int is_repeat,
                                           int modifiers) {
    using namespace vellum::view::web;
    const auto alive = self->alive;
    const auto disposition = self->router.key(take(name), is_down != 0, is_repeat != 0,
                                              modifiers_from(modifiers));
    if (*alive) self->sync();
    return disposition == vellum::view::PluginKeyDisposition::consumed;
}

EMSCRIPTEN_KEEPALIVE void vellum_input_text(Listeners* self, int step, char* raw) {
    const auto alive = self->alive;
    const std::string text = vellum::view::web::take(raw);
    switch (step) {
        case 0: self->router.text(text); break;
        case 1: self->router.compose_begin(); break;
        case 2: self->router.compose(text); break;
        default: self->router.compose_end(text); break;
    }
    if (*alive) self->sync();
}

EMSCRIPTEN_KEEPALIVE void vellum_input_blur(Listeners* self) { self->router.blur(); }

EMSCRIPTEN_KEEPALIVE void vellum_input_sync(Listeners* self) { self->sync(); }

/// Whether the canvas is visible.
EMSCRIPTEN_KEEPALIVE bool vellum_input_resized(Listeners* self) {
    const auto box = self->box = vellum::view::web::measure_canvas(self->selector);
    // A copy, because the host may destroy the listeners in it.
    if (const auto resized = self->resized) resized(box);
    return box.width > 0;
}

} // extern "C"
