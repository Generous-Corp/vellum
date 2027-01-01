#include "framework_test.hpp"
#include "x11_display.hpp"

#include <vellum/view/frame_clock.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/text_editor.hpp>
#include <vellum/view/ui_components.hpp>
#include <vellum/view/view.hpp>

#include <X11/Xatom.h>
#include <X11/XKBlib.h>
#include <X11/Xlib.h>
#include <X11/cursorfont.h>
#include <X11/extensions/Xfixes.h>
#include <X11/extensions/XTest.h>
#include <X11/keysym.h>
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <memory>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <cmath>
#include <cstdint>

namespace {

using vellum::view::PluginViewHost;

// Xvfb resets when its last client leaves and refuses connections meanwhile, so
// the next case would skip. One connection stays open across the cases.
[[maybe_unused]] Display* const keep_server_alive =
    framework_test::open_x_display();

FRAMEWORK_TEST(x11_child_attaches_resizes_and_maps) {
    Display* display = XOpenDisplay(nullptr);
    if (!display) {
        framework_test::skip_case("no X display (run under xvfb-run)");
        return;
    }

    const Window parent = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0,
                                              640, 480, 0, 0, 0);
    XMapWindow(display, parent);
    XSync(display, False);

    vellum::view::View root;
    root.set_bounds({0, 0, 400, 300});
    PluginViewHost::Options options;
    options.size = {320, 240};
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) {
        XDestroyWindow(display, parent);
        XCloseDisplay(display);
        return;
    }

    host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(parent)));
    CHECK(host->is_attached());
    CHECK(host->native_handle() != nullptr);
    host->set_size(500, 280);
    CHECK(host->get_size().width == 500);
    CHECK(host->get_size().height == 280);

    host->set_design_viewport(400, 300);
    float sx = 0, sy = 0, tx = 0, ty = 0;
    CHECK(host->design_viewport_transform(sx, sy, tx, ty));
    CHECK(sx > 0 && sy > 0);
    host->pump_x_events();
    host->detach();
    CHECK(!host->is_attached());

    host.reset();
    XDestroyWindow(display, parent);
    XCloseDisplay(display);
}

// set_size() only flushes, so the ConfigureNotify for the first of two quick
// resizes is still queued when the second is issued. Taken at face value it
// reports the earlier size to the plug-in after the later one was requested.
FRAMEWORK_TEST(x11_stale_resize_echo_is_not_reported) {
    Display* display = XOpenDisplay(nullptr);
    if (!display) {
        framework_test::skip_case("no X display (run under xvfb-run)");
        return;
    }

    const Window parent = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0,
                                              640, 480, 0, 0, 0);
    XMapWindow(display, parent);
    XSync(display, False);

    vellum::view::View root;
    root.set_bounds({0, 0, 400, 300});
    PluginViewHost::Options options;
    options.size = {320, 240};
    auto host = PluginViewHost::create(root, options);
    CHECK(host != nullptr);
    if (!host) {
        XDestroyWindow(display, parent);
        XCloseDisplay(display);
        return;
    }

    host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(parent)));
    host->pump_x_events();
    std::vector<std::pair<uint32_t, uint32_t>> reported;
    host->set_resize_callback(
        [&reported](uint32_t w, uint32_t h) { reported.emplace_back(w, h); });

    host->set_size(360, 250);
    host->set_size(500, 280);
    // The host runs on its own connection; wait until the server has applied
    // both resizes so both ConfigureNotify events are queued for the pump.
    XSync(display, False);
    for (int i = 0; i < 50; ++i) {
        host->pump_x_events();
        usleep(10000);
    }

    CHECK(host->get_size().width == 500);
    CHECK(host->get_size().height == 280);
    for (const auto& [w, h] : reported) CHECK(w != 360u);

    // Positive control: the pump does report a resize that came from the host
    // (it is newer than the editor's own requests), so the empty list above
    // is the filter's doing and not a pump that never reports anything.
    XResizeWindow(display, static_cast<Window>(reinterpret_cast<uintptr_t>(host->native_handle())),
                  410, 290);
    XSync(display, False);
    for (int i = 0; i < 50 && reported.empty(); ++i) {
        host->pump_x_events();
        usleep(10000);
    }
    CHECK(!reported.empty());
    if (!reported.empty()) CHECK(reported.back() == std::make_pair(410u, 290u));

    host.reset();
    XDestroyWindow(display, parent);
    XCloseDisplay(display);
}

// Input tests. The X server generates every event through XTest, and reaches
// the editor inside a window the "DAW" (this test's own connection) owns.

struct Probe : vellum::view::View {
    std::vector<vellum::view::MouseEvent> events;
    void on_mouse_event(const vellum::view::MouseEvent& event) override { events.push_back(event); }

    std::vector<vellum::view::MouseEvent> of(vellum::view::MousePhase phase) const {
        std::vector<vellum::view::MouseEvent> found;
        for (const auto& event : events)
            if (!event.is_wheel && event.phase == phase) found.push_back(event);
        return found;
    }
};

using vellum::view::MouseButton;
using vellum::view::MousePhase;

// Turns the X server's key repeat off, and back as it was. A key stays down here
// while the editor paints, and the first text on a software adapter can take
// two seconds to compile.
class NoKeyRepeat {
public:
    explicit NoKeyRepeat(Display* display) : display_(display) {
        XKeyboardState state{};
        XGetKeyboardControl(display, &state);
        was_on_ = state.global_auto_repeat == AutoRepeatModeOn;
        XAutoRepeatOff(display);
    }
    ~NoKeyRepeat() { restore(); }
    // Before the connection closes.
    void restore() {
        if (std::exchange(was_on_, false)) XAutoRepeatOn(display_);
    }

private:
    Display* display_;
    bool was_on_ = false;
};

// Makes one key repeat soon and often, whatever the X server is set to, and puts
// its settings back. It is for use inside a NoKeyRepeat, so repeat ends off.
class FastKeyRepeat {
public:
    FastKeyRepeat(Display* display, KeyCode code) : display_(display), code_(code) {
        XKeyboardState state{};
        XGetKeyboardControl(display, &state);
        repeated_ = state.auto_repeats[code / 8] >> (code % 8) & 1;
        XkbGetAutoRepeatRate(display, XkbUseCoreKbd, &delay_, &interval_);
        set_key(AutoRepeatModeOn);
        XkbSetAutoRepeatRate(display, XkbUseCoreKbd, 200, 40);
        XAutoRepeatOn(display);
    }
    ~FastKeyRepeat() {
        XAutoRepeatOff(display_);
        XkbSetAutoRepeatRate(display_, XkbUseCoreKbd, delay_, interval_);
        set_key(repeated_ ? AutoRepeatModeOn : AutoRepeatModeOff);
        XSync(display_, False);
    }
    FastKeyRepeat(const FastKeyRepeat&) = delete;
    FastKeyRepeat& operator=(const FastKeyRepeat&) = delete;

private:
    void set_key(int mode) {
        XKeyboardControl control{};
        control.key = code_;
        control.auto_repeat_mode = mode;
        XChangeKeyboardControl(display_, KBKey | KBAutoRepeatMode, &control);
    }
    Display* display_;
    KeyCode code_;
    bool repeated_ = false;
    unsigned delay_ = 0, interval_ = 0;
};

// A 640x480 DAW window holding a 400x300 editor at (60, 40).
class Editor {
public:
    using Keyboard = PluginViewHost::Options::Keyboard;

    explicit Editor(Display* display, float design_width = 0, float design_height = 0,
                    Keyboard keyboard = Keyboard::shared_with_host)
        : display_(display), no_repeat_(display) {
        daw = XCreateSimpleWindow(display, DefaultRootWindow(display), 30, 20, 640, 480, 0, 0, 0);
        XSelectInput(display, daw, KeyPressMask | KeyReleaseMask);
        XMapWindow(display, daw);
        frame = XCreateSimpleWindow(display, daw, 60, 40, 400, 300, 0, 0, 0);
        XMapWindow(display, frame);
        XSync(display, False);
        XTestFakeMotionEvent(display, DefaultScreen(display), 0, 0, CurrentTime);
        root.set_bounds({0, 0, 400, 300});
        PluginViewHost::Options options;
        options.size = {400, 300};
        options.keyboard = keyboard;
        host = PluginViewHost::create(root, options);
        host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(frame)));
        if (design_width > 0) host->set_design_viewport(design_width, design_height);
        settle();
    }
    ~Editor() {
        host.reset();
        if (daw) XDestroyWindow(display_, daw);
        no_repeat_.restore();
        XCloseDisplay(display_);
    }

    template <typename V>
    V* add(vellum::view::Rect bounds) {
        auto view = std::make_unique<V>();
        view->set_bounds(bounds);
        auto* raw = view.get();
        root.add_child(std::move(view));
        return raw;
    }

    // Coordinates are editor window pixels; they may lie outside it.
    void move(int x, int y) {
        XTestFakeMotionEvent(display_, DefaultScreen(display_), 30 + 60 + x, 20 + 40 + y,
                             CurrentTime);
        settle();
    }
    void button(unsigned number, bool down) {
        XTestFakeButtonEvent(display_, number, down, CurrentTime);
        settle();
    }
    void click(int x, int y, unsigned number = 1) {
        move(x, y);
        button(number, true);
        button(number, false);
    }
    void key(KeySym symbol, bool down) {
        XTestFakeKeyEvent(display_, XKeysymToKeycode(display_, symbol), down, CurrentTime);
        settle();
    }
    void tap(KeySym symbol) {
        key(symbol, true);
        key(symbol, false);
    }
    void chord(KeySym modifier, KeySym symbol) {
        key(modifier, true);
        tap(symbol);
        key(modifier, false);
    }
    // A physical key, whatever the layout puts on it.
    void tap_code(unsigned code) {
        XTestFakeKeyEvent(display_, code, True, CurrentTime);
        XTestFakeKeyEvent(display_, code, False, CurrentTime);
        settle();
    }
    Window focus() {
        Window window = None;
        int revert = 0;
        XGetInputFocus(display_, &window, &revert);
        return window;
    }
    // Keys that reached the DAW since the last call.
    struct Key {
        KeySym symbol;
        bool down;
        bool synthetic;
        bool operator==(const Key&) const = default;
    };
    std::vector<Key> daw_keys() { return keys_of(daw); }
    std::vector<Key> keys_of(Window window) {
        std::vector<Key> keys;
        XSync(display_, False);
        for (XEvent event; XCheckWindowEvent(display_, window, KeyPressMask | KeyReleaseMask, &event);)
            keys.push_back({XLookupKeysym(&event.xkey, 0), event.type == KeyPress,
                            event.xkey.send_event != False});
        return keys;
    }
    void settle() {
        XSync(display_, False);
        for (int i = 0; i < 6 && host; ++i) {
            host->pump_x_events();
            usleep(4000);
        }
    }

    Display* display() const { return display_; }

    Window daw = 0;
    Window frame = 0;
    vellum::view::View root;
    std::unique_ptr<PluginViewHost> host;

private:
    Display* display_;
    NoKeyRepeat no_repeat_;
};

// The connection an input case uses, or null after marking the case skipped.
Display* open_input_display() {
    Display* display = XOpenDisplay(nullptr);
    if (!display) {
        framework_test::skip_case("no X display (run under xvfb-run)");
        return nullptr;
    }
    int event = 0, error = 0, major = 0, minor = 0;
    if (!XTestQueryExtension(display, &event, &error, &major, &minor)) {
        framework_test::skip_case("the X server has no XTest extension");
        XCloseDisplay(display);
        return nullptr;
    }
    return display;
}

// Each test runs on its own Xvfb. Keep the property as it was for other cases.
class DesktopDpi {
public:
    explicit DesktopDpi(Display* display) : display_(display) {
        atom_ = XInternAtom(display_, "RESOURCE_MANAGER", False);
        Atom type = None;
        int format = 0;
        unsigned long count = 0, remaining = 0;
        unsigned char* bytes = nullptr;
        XGetWindowProperty(display_, DefaultRootWindow(display_), atom_, 0, 16384, False,
                           XA_STRING, &type, &format, &count, &remaining, &bytes);
        existed_ = type == XA_STRING && format == 8;
        if (existed_ && bytes) saved_.assign(reinterpret_cast<char*>(bytes), count);
        if (bytes) XFree(bytes);
    }
    ~DesktopDpi() {
        if (existed_) put(saved_);
        else XDeleteProperty(display_, DefaultRootWindow(display_), atom_);
        XSync(display_, False);
    }
    void put(const std::string& resources) {
        XChangeProperty(display_, DefaultRootWindow(display_), atom_, XA_STRING, 8, PropModeReplace,
                        reinterpret_cast<const unsigned char*>(resources.data()), resources.size());
        XSync(display_, False);
    }
private:
    Display* display_;
    Atom atom_ = None;
    bool existed_ = false;
    std::string saved_;
};

void check_native_size(Editor& editor, int width, int height) {
    XWindowAttributes attributes{};
    CHECK(XGetWindowAttributes(editor.display(), static_cast<Window>(
        reinterpret_cast<uintptr_t>(editor.host->native_handle())), &attributes));
    CHECK(attributes.width == width);
    CHECK(attributes.height == height);
}

FRAMEWORK_TEST(x11_scaled_sizes_clicks_wheel_hover_and_overlays) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* small = editor.add<Probe>({40, 40, 8, 8});
    int clicks = 0;
    small->on_click = [&] { ++clicks; };
    auto* combo = editor.add<vellum::view::ComboBox>({70, 20, 120, 24});
    combo->set_items({"Sine", "Saw", "Square"});
    for (float scale : {1.0f, 1.25f, 1.5f, 2.0f}) {
        editor.host->set_scale_factor(scale);
        editor.host->set_size(201, 151);
        editor.settle();
        check_native_size(editor, std::lround(201 * scale), std::lround(151 * scale));
        const int edge = static_cast<int>(40 * scale);
        editor.click(edge, edge);
        CHECK(clicks == 1);
        CHECK(small->is_hovered());
        editor.click(edge - 1, edge);
        CHECK(clicks == 1);
        CHECK(!small->is_hovered());
        editor.click(edge, edge, 4);
        CHECK(!small->events.empty());
        bool wheel = false;
        for (const auto& event : small->events) {
            if (!event.is_wheel) continue;
            wheel = true;
            CHECK(event.window_position.x == 40 && event.window_position.y == 40);
            CHECK(event.scroll_delta_y == -1);
        }
        CHECK(wheel);
        small->events.clear();
        clicks = 0;
        editor.click(100 * scale, 30 * scale);
        CHECK(combo->is_open());
        float x = 0, y = 0, w = 0, h = 0;
        CHECK(combo->dropdown_window_rect(x, y, w, h));
        editor.click((x + 20) * scale, (y + h - 6) * scale);
        CHECK(combo->selected() == 2);
        CHECK(!combo->is_open());
    }
}

FRAMEWORK_TEST(x11_desktop_scale_changes_and_host_override) {
    Display* display = open_input_display();
    if (!display) return;
    // A separate connection outlives Editor, which closes its connection.
    Display* settings = framework_test::open_x_display();
    CHECK(settings != nullptr);
    if (!settings) { XCloseDisplay(display); return; }
    {
        DesktopDpi dpi(settings);
        dpi.put("Xft.dpi: 120\n");
        Editor editor(display);
        CHECK(editor.host->scale_factor() == 1.25f);
        editor.host->set_size(201, 151);
        dpi.put("Xft.dpi: 144\n");
        editor.settle();
        CHECK(editor.host->scale_factor() == 1.5f);
        check_native_size(editor, 302, 227);
        dpi.put("Xft.dpi: broken\n");
        editor.settle();
        CHECK(editor.host->scale_factor() == 1.0f);
        check_native_size(editor, 201, 151);
        // Equal values still establish the caller's policy.
        editor.host->set_scale_factor(1);
        dpi.put("Xft.dpi: 192\n");
        editor.settle();
        CHECK(editor.host->scale_factor() == 1.0f);
        editor.host->set_size(205, 155);
        editor.host->set_scale_factor(2);
        editor.settle();
        check_native_size(editor, 410, 310);
        CHECK(editor.host->get_size().width == 205);
        CHECK(editor.host->get_size().height == 155);
        // Neither an event selection nor a window on the DAW connection changed.
        XWindowAttributes attributes{};
        XGetWindowAttributes(display, editor.daw, &attributes);
        CHECK(attributes.your_event_mask == (KeyPressMask | KeyReleaseMask));
    }
    XCloseDisplay(settings);
}

FRAMEWORK_TEST(x11_scale_hover_delivery_may_destroy_detach_or_move_the_editor) {
    for (int action = 0; action < 3; ++action) {
        Display* display = open_input_display();
        if (!display) return;
        Editor editor(display);
        auto* small = editor.add<Probe>({40, 40, 8, 8});
        editor.host->set_scale_factor(1);
        editor.move(40, 40);
        CHECK(small->is_hovered());
        bool delivered = false;
        small->on_hover_leave = [&] {
            if (std::exchange(delivered, true)) return;
            if (action == 0) editor.host.reset();
            else if (action == 1) editor.host->detach();
            else editor.host->attach_to_parent(
                reinterpret_cast<void*>(static_cast<uintptr_t>(editor.frame)));
        };
        editor.host->set_scale_factor(2);
        CHECK(delivered);
        if (action == 0) CHECK(editor.host == nullptr);
        else CHECK(editor.host->is_attached() == (action == 2));
        small->on_hover_leave = {};
    }
}

FRAMEWORK_TEST(x11_native_resize_reports_view_units_at_fractional_scale) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    editor.host->set_scale_factor(1.5f);
    editor.settle();
    std::vector<std::pair<unsigned, unsigned>> reports;
    editor.host->set_resize_callback([&](unsigned w, unsigned h) { reports.emplace_back(w, h); });
    XResizeWindow(display, static_cast<Window>(reinterpret_cast<uintptr_t>(editor.host->native_handle())),
                  301, 227);
    editor.settle();
    check_native_size(editor, 301, 227);
    CHECK((reports == std::vector<std::pair<unsigned, unsigned>>{{201, 151}}));
}

FRAMEWORK_TEST(x11_clicks_carry_button_count_modifiers_and_position) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* left = editor.add<Probe>({0, 0, 200, 300});
    auto* right = editor.add<Probe>({200, 0, 200, 300});
    int clicks = 0;
    right->on_click = [&] { ++clicks; };

    editor.click(250, 100);
    CHECK(clicks == 1);
    editor.click(250, 100);
    editor.key(XK_Shift_L, true);
    editor.click(300, 200, 3);
    editor.key(XK_Shift_L, false);

    CHECK(left->of(MousePhase::press).empty());
    const auto presses = right->of(MousePhase::press);
    CHECK(presses.size() == 3);
    CHECK(right->of(MousePhase::release).size() == 3);
    if (presses.size() != 3) return;
    CHECK(presses[0].position.x == 50 && presses[0].position.y == 100);
    CHECK(presses[0].button == MouseButton::left && presses[0].click_count == 1);
    CHECK(presses[0].modifiers == 0);
    CHECK(presses[1].click_count == 2);
    CHECK(presses[2].button == MouseButton::right && presses[2].click_count == 1);
    CHECK(presses[2].modifiers == vellum::view::kModShift);
}

FRAMEWORK_TEST(x11_a_drag_goes_on_and_ends_outside_the_window) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* probe = editor.add<Probe>({0, 0, 400, 300});

    editor.move(380, 150);
    CHECK(probe->is_hovered());
    editor.button(1, true);
    editor.move(450, 150);  // over the DAW
    editor.move(-20, 150);
    editor.button(1, false);
    const auto drags = probe->of(MousePhase::drag);
    CHECK(drags.size() >= 2);
    if (drags.size() >= 2) {
        CHECK(drags.front().position.x == 450);
        CHECK(drags.back().position.x == -20);
    }
    CHECK(probe->of(MousePhase::release).size() == 1);
    CHECK(!probe->is_hovered());

    // The drag left nothing held: the next move only hovers.
    editor.move(100, 100);
    CHECK(probe->is_hovered());
    CHECK(probe->of(MousePhase::drag).size() == drags.size());
    editor.move(450, 150);
    CHECK(!probe->is_hovered());
}

FRAMEWORK_TEST(x11_wheel_buttons_scroll_both_axes) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* probe = editor.add<Probe>({0, 0, 400, 300});
    for (unsigned number : {4u, 5u, 6u, 7u}) editor.click(200, 150, number);

    std::vector<std::pair<float, float>> steps;
    for (const auto& event : probe->events)
        if (event.is_wheel) {
            CHECK(!event.scroll_precise);
            steps.emplace_back(event.scroll_delta_x, event.scroll_delta_y);
        }
    CHECK((steps == std::vector<std::pair<float, float>>{{0, -1}, {0, 1}, {-1, 0}, {1, 0}}));
    CHECK(probe->of(MousePhase::press).empty());
}

FRAMEWORK_TEST(x11_an_open_dropdown_takes_clicks_and_keys_over_another_control) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* combo = editor.add<vellum::view::ComboBox>({20, 20, 200, 30});
    combo->set_items({"Sine", "Saw", "Square"});
    auto* covered = editor.add<Probe>({0, 60, 400, 240});
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);

    editor.click(100, 35);
    CHECK(combo->is_open());
    float x = 0, y = 0, w = 0, h = 0;
    CHECK(combo->dropdown_window_rect(x, y, w, h));
    editor.click(static_cast<int>(x + 20), static_cast<int>(y + h - 6));  // the last row
    CHECK(combo->selected() == 2);
    CHECK(!combo->is_open());
    CHECK(covered->of(MousePhase::press).empty());
    CHECK(editor.focus() == editor.daw);

    // Open, the dropdown takes its own keys and the DAW keeps the others.
    editor.click(100, 35);
    CHECK(combo->is_open());
    CHECK(editor.focus() != editor.daw);
    editor.tap(XK_Up);
    editor.tap(XK_space);
    editor.tap(XK_Return);
    CHECK(combo->selected() == 1);
    CHECK(!combo->is_open());
    CHECK(editor.focus() == editor.daw);
    using Keys = std::vector<Editor::Key>;
    CHECK(editor.daw_keys() == (Keys{{XK_space, true, true}, {XK_space, false, true}}));

    // A window manager's grab may take the release of the key that closed it.
    editor.click(100, 35);
    editor.key(XK_Return, true);
    CHECK(!combo->is_open());
    CHECK(editor.focus() != editor.daw);
    XGrabKeyboard(display, DefaultRootWindow(display), False, GrabModeAsync, GrabModeAsync,
                  CurrentTime);
    editor.key(XK_Return, false);
    XUngrabKeyboard(display, CurrentTime);
    editor.settle();
    CHECK(editor.focus() == editor.daw);
    CHECK(editor.daw_keys().empty());

    // The keyboard goes back as soon as a timer or a script closes it, too.
    editor.click(100, 35);
    CHECK(editor.focus() != editor.daw);
    vellum::view::ComboBox::close_active_popup(editor.root);
    editor.settle();
    CHECK(editor.focus() == editor.daw);

    // Losing the keyboard closes it.
    editor.click(100, 35);
    CHECK(combo->is_open());
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.move(300, 200);
    CHECK(!combo->is_open());
}

FRAMEWORK_TEST(x11_the_daw_keeps_its_keys_under_the_pointer) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.move(200, 150);
    editor.tap(XK_a);
    CHECK(editor.daw_keys() ==
          (std::vector<Editor::Key>{{XK_a, true, false}, {XK_a, false, false}}));
}

// Typing. No case sets a locale: a plug-in may not, and a DAW may not have.

using vellum::view::TextEditor;

// Switches the X server's layout, and back to the map it had when the case ends.
class Layout {
public:
    explicit Layout(const char* name) {
        settings_ = settings();
        map_ = map();
        set(name);
    }
    ~Layout() { CHECK(restore()); }
    void set(const char* name) {
        ok = !map_.empty() && std::system((std::string("setxkbmap ") + name).c_str()) == 0;
    }
    bool restore() {
        // An empty option first clears the ones in force.
        std::string command = "setxkbmap -option ''";
        std::istringstream lines(settings_);
        for (std::string name, value; lines >> name >> value;) {
            name.pop_back();  // the colon
            command += " -" + (name == "options" ? "option" : name) + " '" + value + "'";
        }
        if (std::system(command.c_str()) != 0) return false;
        if (map() == map_) return true;
        // The settings did not describe it: someone had loaded or changed a map.
        FILE* upload = popen("xkbcomp -w 0 - \"$DISPLAY\"", "w");
        if (!upload) return false;
        const bool written = std::fwrite(map_.data(), 1, map_.size(), upload) == map_.size();
        return pclose(upload) == 0 && written;
    }
    static std::string settings() { return output_of("setxkbmap -query"); }
    static std::string map() { return output_of("xkbcomp -w 0 \"$DISPLAY\" -"); }
    bool ok = false;

private:
    static std::string output_of(const char* command) {
        std::string output;
        FILE* stream = popen(command, "r");
        if (!stream) return output;
        char part[4096];
        for (std::size_t size; (size = std::fread(part, 1, sizeof part, stream)) > 0;)
            output.append(part, size);
        return pclose(stream) == 0 ? output : std::string();
    }

    std::string settings_, map_;
};

FRAMEWORK_TEST(x11_a_layout_case_leaves_the_keyboard_as_it_was) {
    Display* display = open_input_display();
    if (!display) return;
    {
        Layout original("us");
        CHECK(std::system("setxkbmap -layout fr -variant bepo -option '' -option ctrl:nocaps") == 0);
        const auto settings = Layout::settings(), map = Layout::map();
        CHECK(!map.empty());
        {
            Layout other("de");
            CHECK(other.ok);
            CHECK(Layout::map() != map);
        }
        CHECK(Layout::settings() == settings);
        CHECK(Layout::map() == map);
    }
    XCloseDisplay(display);
}

FRAMEWORK_TEST(x11_typing_reaches_a_focused_text_field_and_only_that) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);

    editor.click(100, 35);
    CHECK(editor.focus() != editor.daw);
    editor.tap(XK_a);
    editor.chord(XK_Shift_L, XK_b);
    editor.tap(XK_space);
    editor.tap(XK_c);
    CHECK(field->text() == "aB c");
    editor.tap(XK_BackSpace);
    editor.tap(XK_Left);
    editor.tap(XK_x);
    CHECK(field->text() == "aBx ");
    editor.chord(XK_Control_L, XK_a);
    editor.tap(XK_d);
    CHECK(field->text() == "d");

    // What the field cannot use is the DAW's: its shortcuts and menus.
    editor.daw_keys();
    editor.chord(XK_Alt_L, XK_f);
    editor.tap(XK_F5);
    CHECK(field->text() == "d");
    int letters = 0, functions = 0;
    for (const auto& key : editor.daw_keys()) {
        letters += key.symbol == XK_f;
        functions += key.symbol == XK_F5;
    }
    CHECK(letters == 2);
    CHECK(functions == 2);

    // The DAW takes the keyboard, and the field does not take it back.
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.settle();
    CHECK(editor.focus() == editor.daw);
    editor.tap(XK_space);
    CHECK(field->text() == "d");
    using Keys = std::vector<Editor::Key>;
    CHECK(editor.daw_keys() == (Keys{{XK_space, true, false}, {XK_space, false, false}}));

    // The keyboard goes back when the field loses the focus.
    editor.click(100, 35);
    CHECK(editor.focus() != editor.daw);
    field->release_input_focus();
    editor.settle();
    CHECK(editor.focus() == editor.daw);
}

// The one case with the X server's key repeat on, as a user has it.
FRAMEWORK_TEST(x11_a_held_key_repeats_in_the_field_or_in_the_daw) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.click(100, 35);
    // The first text is drawn before a key is held: it can take seconds.
    editor.tap(XK_a);
    editor.host->present_first_frame();
    CHECK(field->text() == "a");
    editor.daw_keys();

    const auto hold = [&](KeySym symbol) {
        const FastKeyRepeat repeat(display, XKeysymToKeycode(display, symbol));
        editor.key(symbol, true);
        for (int i = 0; i < 40; ++i) editor.settle();  // about a second
        editor.key(symbol, false);
    };
    hold(XK_b);
    CHECK(field->text().size() > 3);
    CHECK(field->text() == "a" + std::string(field->text().size() - 1, 'b'));
    CHECK(editor.daw_keys().empty());

    // The field has no use for F5: the DAW gets each press and one release.
    const std::string typed = field->text();
    hold(XK_F5);
    CHECK(field->text() == typed);
    const auto keys = editor.daw_keys();
    CHECK(keys.size() > 3);
    for (std::size_t i = 0; i < keys.size(); ++i)
        CHECK((keys[i] == Editor::Key{XK_F5, i + 1 < keys.size(), true}));

    // The next press is a new one.
    editor.tap(XK_c);
    CHECK(field->text() == typed + "c");
}

FRAMEWORK_TEST(x11_other_layouts_and_dead_keys_type_their_letters) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.click(100, 35);

    // Physical keys, named by the letters of a US keyboard.
    constexpr unsigned kApostrophe = 48, kEqual = 21, kQ = 24, kE = 26, kA = 38, kRightAlt = 108;
    Layout layout("de");
    CHECK(layout.ok);
    editor.settle();
    editor.tap_code(kApostrophe);
    CHECK(field->text() == "\u00e4");
    editor.tap_code(kEqual);  // the acute accent alone types nothing yet
    CHECK(field->text() == "\u00e4");
    editor.tap_code(kE);
    CHECK(field->text() == "\u00e4\u00e9");
    XTestFakeKeyEvent(display, kRightAlt, True, CurrentTime);
    editor.tap_code(kQ);
    XTestFakeKeyEvent(display, kRightAlt, False, CurrentTime);
    editor.settle();
    CHECK(field->text() == "\u00e4\u00e9@");

    layout.set("ru");
    CHECK(layout.ok);
    editor.settle();
    editor.tap_code(kA);
    CHECK(field->text() == "\u00e4\u00e9@\u0444");

    // The DAW sees neither the composed letter's keys nor their releases.
    XSync(display, False);
    for (XEvent event;
         XCheckWindowEvent(display, editor.daw, KeyPressMask | KeyReleaseMask, &event);) {
        CHECK(event.xkey.keycode != kEqual);
        CHECK(event.xkey.keycode != kE);
    }
}

// A callback may open a window whose own loop runs the plug-in's timer.
FRAMEWORK_TEST(x11_a_tick_inside_a_callback_handles_the_events_that_follow) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.click(100, 35);
    std::string inside;
    int depth = 0, deepest = 0;
    field->on_change = [&](const std::string&) {
        deepest = std::max(deepest, ++depth);
        if (depth == 1) {
            editor.host->advance_frame(20.0);
            inside = field->text();
        }
        --depth;
    };
    // Three keys wait when the tick begins.
    for (const KeySym symbol : {XK_a, XK_b, XK_c})
        for (const int down : {True, False})
            XTestFakeKeyEvent(display, XKeysymToKeycode(display, symbol), down, CurrentTime);
    XSync(display, False);
    usleep(20000);
    editor.host->advance_frame(19.0);
    editor.settle();
    CHECK(deepest == 2);
    CHECK(inside == "abc");
    CHECK(field->text() == "abc");
    CHECK(editor.daw_keys().empty());
    editor.tap(XK_a);  // the first key again, now without a tick inside
    CHECK(field->text() == "abca");
    CHECK(editor.daw_keys().empty());
}

// The same when a view's key handler runs the tick, whichever way it answers.
FRAMEWORK_TEST(x11_a_tick_inside_a_key_handler_keeps_a_key_whole) {
    struct Keys : vellum::view::View {
        std::vector<std::pair<bool, bool>> seen;  // down, repeat
        std::function<void()> on_press;
        bool takes = true;
        Keys() { set_focusable(true); }
        bool accepts_text_input() const override { return true; }
        bool on_key_event(const vellum::view::KeyEvent& event) override {
            seen.emplace_back(event.is_down, event.is_repeat);
            if (const auto press = event.is_down ? on_press : nullptr) press();
            return takes;
        }
    };
    for (const bool takes : {true, false}) {
        Display* display = open_input_display();
        if (!display) return;
        Editor editor(display);
        auto* view = editor.add<Keys>({20, 20, 200, 30});
        view->takes = takes;
        XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
        editor.settle();
        view->claim_input_focus();
        editor.settle();
        CHECK(editor.focus() != editor.daw);
        editor.daw_keys();
        int ticks = 0;
        view->on_press = [&] {
            if (ticks++ == 0) editor.host->advance_frame(20.0);
        };
        const auto queue_tap = [&](KeySym symbol) {
            for (const int down : {True, False})
                XTestFakeKeyEvent(display, XKeysymToKeycode(display, symbol), down, CurrentTime);
            XSync(display, False);
            usleep(20000);
        };
        // F5 is no text, so what the view declines is the DAW's.
        queue_tap(XK_F5);
        editor.host->advance_frame(19.0);
        editor.settle();
        using Seen = std::vector<std::pair<bool, bool>>;
        using DawKeys = std::vector<Editor::Key>;
        const Seen whole = takes ? Seen{{true, false}, {false, false}} : Seen{{true, false}};
        const DawKeys passed = takes ? DawKeys{} : DawKeys{{XK_F5, true, true}, {XK_F5, false, true}};
        CHECK(view->seen == whole);
        CHECK(editor.daw_keys() == passed);
        // The next press of the key is a new one.
        view->seen.clear();
        editor.tap(XK_F5);
        CHECK(view->seen == whole);
        CHECK(editor.daw_keys() == passed);
    }
}

// A close or a detach inside a handler ends the input there, even while the
// host lives on until the handler returns.
FRAMEWORK_TEST(x11_nothing_queued_reaches_an_editor_closed_in_a_key_handler) {
    enum class Ends { closes, detaches, moves };
    for (const Ends ends : {Ends::closes, Ends::detaches, Ends::moves}) {
        Display* display = open_input_display();
        if (!display) return;
        Editor editor(display);
        auto* field = editor.add<TextEditor>({20, 20, 200, 30});
        XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
        editor.click(100, 35);
        int changes = 0;
        field->on_change = [&](const std::string&) {
            ++changes;
            if (ends == Ends::closes) PluginViewHost::close(std::move(editor.host));
            else editor.host->detach();
            if (ends == Ends::moves)
                editor.host->attach_to_parent(
                    reinterpret_cast<void*>(static_cast<uintptr_t>(editor.daw)));
            // A view that still wants keys must not get the ones queued before.
            field->claim_input_focus();
        };
        for (const KeySym symbol : {XK_a, XK_b})
            for (const int down : {True, False})
                XTestFakeKeyEvent(display, XKeysymToKeycode(display, symbol), down, CurrentTime);
        XTestFakeMotionEvent(display, DefaultScreen(display), 200, 200, CurrentTime);
        XSync(display, False);
        usleep(20000);
        {
            const vellum::view::EditorCallScope call;
            auto* const host = editor.host.get();
            host->advance_frame(5.0);
            // Still inside the call, so a closed host is not destroyed yet.
            host->pump_x_events();
        }
        CHECK(changes == 1);
        CHECK(field->text() == "a");
        if (ends == Ends::closes) CHECK(editor.host == nullptr);
        else CHECK(editor.host->is_attached() == (ends == Ends::moves));
        if (ends != Ends::moves) CHECK(editor.focus() == editor.daw);
        field->on_change = nullptr;
        if (ends == Ends::moves) {
            editor.settle();
            editor.tap(XK_c);
            CHECK(field->text() == "ac");
        }
    }
}

FRAMEWORK_TEST(x11_a_text_callback_may_destroy_the_editor) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.click(100, 35);
    int changes = 0;
    field->on_change = [&](const std::string&) {
        ++changes;
        editor.host.reset();
    };
    editor.key(XK_a, true);
    CHECK(changes == 1);
    CHECK(editor.host == nullptr);
    editor.key(XK_a, false);
    CHECK(editor.focus() == editor.daw);
}

FRAMEWORK_TEST(x11_a_field_focused_by_a_script_types_only_in_the_active_window) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});

    // Another application has the keyboard, and keeps it.
    const Window other = XCreateSimpleWindow(display, DefaultRootWindow(display), 700, 20, 50, 50,
                                             0, 0, 0);
    XMapWindow(display, other);
    XSync(display, False);
    XSetInputFocus(display, other, RevertToParent, CurrentTime);
    field->claim_input_focus();
    editor.settle();
    CHECK(editor.focus() == other);

    field->release_input_focus();
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.settle();
    field->claim_input_focus();
    editor.settle();
    editor.tap(XK_a);
    CHECK(field->text() == "a");
    XDestroyWindow(display, other);
}

FRAMEWORK_TEST(x11_an_applications_editor_keeps_the_keyboard) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display, 0, 0, Editor::Keyboard::owned);
    XSelectInput(display, editor.frame, KeyPressMask | KeyReleaseMask);
    using vellum::view::KeyCode;
    std::vector<KeyCode> offered;
    editor.root.on_global_key = [&](const vellum::view::KeyEvent& event) {
        if (event.is_down) offered.push_back(event.key);
        return event.key == KeyCode::s;
    };
    XSetInputFocus(display, editor.frame, RevertToParent, CurrentTime);
    editor.settle();
    const Window child = editor.focus();
    CHECK(child != editor.frame);

    // Every key is offered to the editor once. The ones it declines go on to
    // the application's window.
    editor.tap(XK_space);
    editor.tap(XK_s);
    CHECK(offered == (std::vector<KeyCode>{KeyCode::space, KeyCode::s}));
    using Keys = std::vector<Editor::Key>;
    CHECK(editor.keys_of(editor.frame) ==
          (Keys{{XK_space, true, true}, {XK_space, false, true}}));

    // Its text field survives a switch to another window and back.
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});
    editor.click(100, 35);
    editor.tap(XK_a);
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.settle();
    CHECK(editor.focus() == editor.daw);
    XSetInputFocus(display, editor.frame, RevertToParent, CurrentTime);
    editor.settle();
    CHECK(editor.focus() == child);
    editor.tap(XK_b);
    CHECK(field->text() == "ab");
}

// A window of another application, for the keyboard to go to.
Window other_application(Display* display) {
    const Window other = XCreateSimpleWindow(display, DefaultRootWindow(display), 700, 20, 50, 50,
                                             0, 0, 0);
    XMapWindow(display, other);
    XSync(display, False);
    return other;
}

FRAMEWORK_TEST(x11_an_applications_editor_leaves_another_applications_keyboard_alone) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display, 0, 0, Editor::Keyboard::owned);
    editor.add<TextEditor>({20, 20, 200, 30});
    const Window other = other_application(display);
    const Window child =
        static_cast<Window>(reinterpret_cast<uintptr_t>(editor.host->native_handle()));

    // The application's window gets the keyboard and loses it before the editor
    // reads of either.
    XSetInputFocus(display, editor.frame, RevertToParent, CurrentTime);
    XSetInputFocus(display, other, RevertToParent, CurrentTime);
    editor.settle();
    CHECK(editor.focus() == other);

    // Scrolling does not take it, over the editor's window or a text field.
    editor.click(200, 150, 5);
    editor.click(100, 35, 4);
    CHECK(editor.focus() == other);

    // Neither does the end of a click, when the keyboard went away during it.
    editor.move(200, 150);
    editor.button(1, true);
    CHECK(editor.focus() == child);
    XSetInputFocus(display, other, RevertToParent, CurrentTime);
    editor.settle();
    editor.button(1, false);
    CHECK(editor.focus() == other);
    editor.click(200, 150);
    CHECK(editor.focus() == child);

    // The window it was in before is nothing to the editor any more, whether it
    // was detached from there or only moved.
    const Window second = XCreateSimpleWindow(display, editor.daw, 0, 0, 40, 30, 0, 0, 0);
    XMapWindow(display, second);
    XSync(display, False);
    for (const bool detached : {true, false}) {
        if (detached) editor.host->detach();
        editor.host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(second)));
        editor.settle();
        CHECK(editor.host->is_attached());
        XSetInputFocus(display, editor.frame, RevertToParent, CurrentTime);
        editor.settle();
        CHECK(editor.focus() == editor.frame);
        XSetInputFocus(display, second, RevertToParent, CurrentTime);
        editor.settle();
        CHECK(editor.focus() == child);
        editor.host->detach();
        editor.host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(editor.frame)));
        editor.settle();
    }
    XDestroyWindow(display, other);
}

FRAMEWORK_TEST(x11_an_applications_editor_types_again_after_it_was_hidden) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display, 0, 0, Editor::Keyboard::owned);
    auto* field = editor.add<TextEditor>({20, 20, 200, 30});
    const Window child =
        static_cast<Window>(reinterpret_cast<uintptr_t>(editor.host->native_handle()));
    XSetInputFocus(display, editor.frame, RevertToParent, CurrentTime);
    editor.settle();
    editor.click(100, 35);
    editor.tap(XK_a);

    // The editor's own window and its parent, each hidden long enough to notice
    // and only between two ticks.
    std::string typed = "a";
    double now = 100.0;
    for (const Window hidden : {child, editor.frame}) {
        for (const bool noticed : {true, false}) {
            XUnmapWindow(display, hidden);
            if (noticed) {
                editor.settle();
                CHECK(editor.focus() != child);
            }
            XMapWindow(display, hidden);
            editor.settle();
            CHECK(editor.focus() == child);
            editor.tap(XK_b);
            typed += 'b';
            CHECK(field->text() == typed);
        }
    }

    // Shown under another window it is sent no Expose; a tick finds out.
    editor.host->advance_frame(now);
    XUnmapWindow(display, editor.frame);
    editor.settle();
    const Window cover = XCreateSimpleWindow(display, DefaultRootWindow(display), 0, 0, 800, 600,
                                             0, 0, 0);
    XMapRaised(display, cover);
    XMapWindow(display, editor.frame);
    editor.settle();
    editor.host->advance_frame(now += 2.0);
    CHECK(editor.focus() == child);
    XDestroyWindow(display, cover);
    editor.settle();

    // The application moved the keyboard meanwhile, and it stays there.
    const Window sibling = XCreateSimpleWindow(display, editor.daw, 0, 0, 40, 30, 0, 0, 0);
    XMapWindow(display, sibling);
    XUnmapWindow(display, editor.frame);
    editor.settle();
    XSetInputFocus(display, sibling, RevertToParent, CurrentTime);
    XMapWindow(display, editor.frame);
    editor.settle();
    CHECK(editor.focus() == sibling);
    XClearArea(display, child, 0, 0, 0, 0, True);
    editor.settle();
    CHECK(editor.focus() == sibling);
}

FRAMEWORK_TEST(x11_a_focus_change_inside_the_daw_does_not_end_a_drag) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* probe = editor.add<Probe>({0, 0, 400, 300});
    const Window field = XCreateSimpleWindow(display, editor.daw, 0, 0, 40, 20, 0, 0, 0);
    XMapWindow(display, field);
    XSetInputFocus(display, editor.daw, RevertToParent, CurrentTime);
    editor.move(100, 100);
    editor.button(1, true);
    XSetInputFocus(display, field, RevertToParent, CurrentTime);
    editor.move(200, 150);
    CHECK(probe->of(MousePhase::release).empty());
    CHECK(probe->of(MousePhase::drag).size() == 1);
    editor.button(1, false);
    CHECK(probe->of(MousePhase::release).size() == 1);
}

FRAMEWORK_TEST(x11_clicks_land_under_a_design_viewport) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display, 200, 150);  // drawn at twice its size
    auto* probe = editor.add<Probe>({100, 75, 100, 75});
    editor.click(150, 100);
    CHECK(probe->of(MousePhase::press).empty());
    editor.click(300, 200);
    const auto presses = probe->of(MousePhase::press);
    CHECK(presses.size() == 1);
    for (const auto& press : presses) CHECK(press.position.x == 50 && press.position.y == 25);
}

// The picture the X server shows at the pointer.
struct CursorPicture {
    int width = 0, height = 0, hot_x = 0, hot_y = 0;
    std::vector<unsigned long> pixels;
    bool operator==(const CursorPicture&) const = default;

    bool blank() const {
        for (const unsigned long pixel : pixels)
            if ((pixel >> 24 & 0xff) != 0) return false;
        return !pixels.empty();
    }
};

CursorPicture shown_cursor(Display* display) {
    CursorPicture picture;
    if (XFixesCursorImage* image = XFixesGetCursorImage(display)) {
        picture = {image->width, image->height, image->xhot, image->yhot,
                   {image->pixels, image->pixels + image->width * image->height}};
        XFree(image);
    }
    return picture;
}

// What `shape` looks like: the DAW shows it beside the editor.
CursorPicture font_cursor(Editor& editor, unsigned shape) {
    const Cursor cursor = XCreateFontCursor(editor.display(), shape);
    XDefineCursor(editor.display(), editor.daw, cursor);
    editor.move(-20, -20);
    const auto picture = shown_cursor(editor.display());
    XUndefineCursor(editor.display(), editor.daw);
    XFreeCursor(editor.display(), cursor);
    return picture;
}

// Null after marking the case skipped.
Display* open_cursor_display() {
    Display* display = open_input_display();
    int event = 0, error = 0, major = 2, minor = 0;
    if (!display || (XFixesQueryExtension(display, &event, &error) &&
                     XFixesQueryVersion(display, &major, &minor)))
        return display;
    framework_test::skip_case("the X server has no XFixes extension");
    XCloseDisplay(display);
    return nullptr;
}

FRAMEWORK_TEST(x11_each_view_shows_its_own_cursor) {
    using Style = vellum::view::View::CursorStyle;
    Display* display = open_cursor_display();
    if (!display) return;
    Editor editor(display);
    auto* view = editor.add<Probe>({100, 100, 100, 100});
    const std::pair<Style, unsigned> shapes[] = {
        {Style::pointer, XC_hand2},
        {Style::crosshair, XC_crosshair},
        {Style::text, XC_xterm},
        {Style::grab, XC_fleur},
        {Style::not_allowed, XC_X_cursor},
        {Style::horizontal_resize, XC_sb_h_double_arrow},
        {Style::vertical_resize, XC_sb_v_double_arrow},
        {Style::top_left_resize, XC_bottom_right_corner},
        {Style::top_right_resize, XC_bottom_left_corner},
    };
    const auto arrow = font_cursor(editor, XC_left_ptr);
    CHECK(!arrow.pixels.empty() && !arrow.blank());
    for (const auto& [style, shape] : shapes) {
        const auto expected = font_cursor(editor, shape);
        CHECK(expected != arrow);
        view->set_cursor(style);
        editor.move(150, 150);
        CHECK(shown_cursor(display) == expected);
        editor.move(50, 50);  // the editor beside the view
        CHECK(shown_cursor(display) == arrow);
    }
    view->set_cursor(Style::invisible);
    editor.move(150, 150);
    CHECK(shown_cursor(display).blank());
}

FRAMEWORK_TEST(x11_scale_changes_update_hover_and_cursor_under_a_still_pointer) {
    Display* display = open_cursor_display();
    if (!display) return;
    Editor editor(display);
    auto* small = editor.add<Probe>({40, 40, 8, 8});
    small->set_cursor(vellum::view::View::CursorStyle::text);
    const auto beam = font_cursor(editor, XC_xterm);
    const auto arrow = font_cursor(editor, XC_left_ptr);
    editor.move(40, 40);
    CHECK(small->is_hovered());
    CHECK(shown_cursor(display) == beam);
    editor.host->set_scale_factor(2);
    editor.settle();
    CHECK(!small->is_hovered());
    CHECK(shown_cursor(display) == arrow);
    for (float scale : {1.25f, 1.5f, 2.0f}) {
        editor.host->set_scale_factor(scale);
        editor.move(40 * scale, 40 * scale);
        CHECK(small->is_hovered());
        CHECK(shown_cursor(display) == beam);
        editor.move(40 * scale - 1, 40 * scale);
        CHECK(!small->is_hovered());
        CHECK(shown_cursor(display) == arrow);
    }
}

FRAMEWORK_TEST(x11_scaled_design_viewport_clicks_use_view_units) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* small = editor.add<Probe>({20, 20, 8, 8});
    small->set_position(vellum::view::View::Position::absolute);
    small->set_left(20);
    small->set_top(20);
    small->flex().preferred_width = 8;
    small->flex().preferred_height = 8;
    editor.host->set_size(200, 150);
    editor.host->set_design_viewport(100, 75);
    for (float scale : {1.0f, 1.25f, 1.5f, 2.0f}) {
        editor.host->set_scale_factor(scale);
        int clicks = 0;
        small->on_click = [&] { ++clicks; };
        editor.click(40 * scale, 40 * scale);
        CHECK(clicks == 1);
        editor.click(40 * scale - 1, 40 * scale);
        CHECK(clicks == 1);
        small->on_click = {};
    }
}

FRAMEWORK_TEST(x11_the_cursor_follows_a_change_under_a_still_pointer) {
    using Style = vellum::view::View::CursorStyle;
    Display* display = open_cursor_display();
    if (!display) return;
    Editor editor(display);
    auto* view = editor.add<Probe>({100, 100, 100, 100});
    const auto hand = font_cursor(editor, XC_hand2);
    const auto beam = font_cursor(editor, XC_xterm);
    view->set_cursor(Style::pointer);
    editor.move(150, 150);
    CHECK(shown_cursor(display) == hand);
    view->set_cursor(Style::text);
    editor.settle();
    CHECK(shown_cursor(display) == beam);
}

FRAMEWORK_TEST(x11_the_cursor_follows_a_new_design_size_under_a_still_pointer) {
    using Style = vellum::view::View::CursorStyle;
    Display* display = open_cursor_display();
    if (!display) return;
    Editor editor(display);
    auto* view = editor.add<Probe>({50, 30, 50, 40});
    view->set_position(vellum::view::View::Position::absolute);
    view->set_left(50);
    view->set_top(30);
    view->flex().preferred_width = 50;
    view->flex().preferred_height = 40;
    view->set_cursor(Style::text);
    const auto beam = font_cursor(editor, XC_xterm);
    const auto arrow = font_cursor(editor, XC_left_ptr);
    editor.move(150, 100);
    CHECK(shown_cursor(display) == arrow);
    editor.host->set_design_viewport(200, 150);  // now (75, 50), on the view
    editor.settle();
    CHECK(shown_cursor(display) == beam);
    editor.host->set_design_viewport(0, 0);
    editor.settle();
    CHECK(shown_cursor(display) == arrow);
}

FRAMEWORK_TEST(x11_the_cursor_outside_the_editor_is_the_daws) {
    using Style = vellum::view::View::CursorStyle;
    Display* display = open_cursor_display();
    if (!display) return;
    Editor editor(display);
    auto* view = editor.add<Probe>({0, 0, 400, 300});
    view->set_cursor(Style::text);
    const auto beam = font_cursor(editor, XC_xterm);
    const auto cross = font_cursor(editor, XC_crosshair);
    const auto arrow = font_cursor(editor, XC_left_ptr);
    const Cursor daw_cursor = XCreateFontCursor(display, XC_crosshair);
    XDefineCursor(display, editor.daw, daw_cursor);

    editor.move(380, 150);
    editor.button(1, true);
    editor.move(450, 150);
    CHECK(shown_cursor(display) == arrow);  // the drag is still the editor's
    editor.button(1, false);
    CHECK(shown_cursor(display) == cross);
    editor.move(380, 150);
    CHECK(shown_cursor(display) == beam);
    XFreeCursor(display, daw_cursor);
}

// Counts what the editor asks of the frame loop. Paints are only seen with a GPU.
struct Painted : vellum::view::View {
    int paints = 0;
    void paint(vellum::canvas::Canvas&) override { ++paints; }
};

FRAMEWORK_TEST(x11_the_plugin_timer_drives_the_clock_and_the_idle_work) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* view = editor.add<Painted>({0, 0, 400, 300});
    CHECK(editor.root.frame_clock() != nullptr);
    if (editor.root.frame_clock() == nullptr) return;
    auto& clock = *editor.root.frame_clock();
    const bool gpu = editor.host->is_gpu_backed();

    std::vector<float> steps;
    int left = 3;
    clock.subscribe([&](float dt) {
        steps.push_back(dt);
        // The attach may have painted already, before this view was there. A
        // request before the first tick would come back as a later Expose.
        if (steps.size() == 1) view->request_repaint();
        return --left > 0;
    });
    editor.host->advance_frame(10.0);
    const int first_paints = view->paints;
    editor.host->advance_frame(10.1);
    editor.host->advance_frame(10.12);
    editor.host->advance_frame(10.14);  // the subscriber has left
    CHECK(steps.size() == 3);
    if (steps.size() == 3) {
        CHECK(steps[0] > 0.016f && steps[0] < 0.017f);  // the first frame is nominal
        CHECK(steps[1] > 0.099f && steps[1] < 0.101f);  // then the timer's own time
        CHECK(steps[2] > 0.019f && steps[2] < 0.021f);
    }
    if (gpu) CHECK(first_paints > 0);
    CHECK(view->paints == first_paints);  // a silent subscriber costs no frame

    // The idle work runs once a tick, and what it changes shows in that tick.
    int idles = 0;
    editor.host->set_idle_callback([&] { ++idles; view->request_repaint(); });
    editor.host->advance_frame(10.16);
    CHECK(idles == 1);
    if (gpu) CHECK(view->paints == first_paints + 1);
    editor.host->advance_frame(10.18);
    CHECK(idles == 2);
    if (gpu) CHECK(view->paints == first_paints + 2);

    // A timer still queued when the editor closes does nothing.
    editor.host->detach();
    editor.host->advance_frame(10.2);
    CHECK(idles == 2);
}

FRAMEWORK_TEST(x11_idle_work_may_destroy_the_editor) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    int idles = 0;
    editor.host->set_idle_callback([&] {
        ++idles;
        const auto closing = std::move(editor.host);
    });
    PluginViewHost* host = editor.host.get();
    host->advance_frame(1.0);
    CHECK(idles == 1);
    CHECK(editor.host == nullptr);
    CHECK(editor.root.frame_clock() == nullptr);
}

FRAMEWORK_TEST(x11_a_handler_may_destroy_the_editor) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* probe = editor.add<Probe>({0, 0, 400, 300});
    std::vector<std::unique_ptr<PluginViewHost>> closed;
    probe->on_click = [&] { closed.push_back(std::move(editor.host)); closed.clear(); };
    editor.move(100, 100);
    XTestFakeButtonEvent(display, 1, True, CurrentTime);
    XTestFakeButtonEvent(display, 1, False, CurrentTime);
    XTestFakeMotionEvent(display, DefaultScreen(display), 200, 200, CurrentTime);
    XSync(display, False);
    for (int i = 0; i < 20 && editor.host; ++i) {
        editor.host->pump_x_events();
        usleep(4000);
    }
    CHECK(editor.host == nullptr);
    CHECK(probe->of(MousePhase::release).size() == 1);
}

FRAMEWORK_TEST(x11_a_press_a_drag_a_release_or_a_key_may_destroy_the_editor) {
    for (const MousePhase phase : {MousePhase::press, MousePhase::drag, MousePhase::release}) {
        Display* display = open_input_display();
        if (!display) return;
        Editor editor(display);
        auto* pad = editor.add<vellum::view::View>({0, 0, 400, 300});
        int calls = 0;
        pad->on_pointer_event = [&](const vellum::view::MouseEvent& event) {
            if (event.phase != phase) return;
            ++calls;
            editor.host.reset();
        };
        // Queued together, so the host still has events to read when it closes.
        XTestFakeMotionEvent(display, DefaultScreen(display), 190, 160, CurrentTime);
        XTestFakeButtonEvent(display, 1, True, CurrentTime);
        XTestFakeMotionEvent(display, DefaultScreen(display), 200, 170, CurrentTime);
        XTestFakeButtonEvent(display, 1, False, CurrentTime);
        editor.settle();
        CHECK(calls == 1);
        CHECK(editor.host == nullptr);
    }

    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* combo = editor.add<vellum::view::ComboBox>({20, 20, 200, 30});
    combo->set_items({"Sine", "Saw", "Square"});
    combo->on_change = [&](int) { editor.host.reset(); };
    editor.click(100, 35);
    CHECK(combo->is_open());
    editor.tap(XK_Down);
    editor.tap(XK_Return);
    CHECK(editor.host == nullptr);
}

FRAMEWORK_TEST(x11_a_resize_callback_may_destroy_the_editor) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto held = std::make_shared<int>(0);
    std::weak_ptr<int> capture = held;
    bool alive_after_closing = false;
    editor.host->set_resize_callback([&, held](uint32_t, uint32_t) {
        // A callback the host destroyed with itself may not read its captures.
        auto& alive = alive_after_closing;
        auto& watched = capture;
        auto closing = std::move(editor.host);
        closing.reset();
        alive = !watched.expired();
    });
    held.reset();
    XResizeWindow(display,
                  static_cast<Window>(reinterpret_cast<uintptr_t>(editor.host->native_handle())),
                  410, 290);
    editor.settle();
    CHECK(editor.host == nullptr);
    CHECK(alive_after_closing);
}

int foreign_errors = 0;

// An X error the host does not expect ends this whole process, as it would a DAW.
FRAMEWORK_TEST(x11_the_daw_may_destroy_its_window_first) {
    for (const bool pumped : {false, true}) {
        Display* display = open_input_display();
        if (!display) return;
        Editor editor(display);
        auto* combo = editor.add<vellum::view::ComboBox>({20, 20, 200, 30});
        combo->set_items({"Sine", "Saw"});
        editor.click(100, 35);
        CHECK(combo->is_open());
        XDestroyWindow(editor.display(), editor.daw);
        editor.daw = None;
        XSync(editor.display(), False);
        if (pumped) {
            editor.settle();
            CHECK(!editor.host->is_attached());
            CHECK(editor.host->native_handle() == nullptr);
            CHECK(!combo->is_open());
        }
        editor.host->set_size(320, 200);
        editor.host->repaint();
        editor.host->present_first_frame();
        editor.host->detach();
        editor.settle();
        // The window is gone for good, whichever of the two learnt it first.
        CHECK(!editor.host->try_attach_to_parent(
            reinterpret_cast<void*>(static_cast<uintptr_t>(DefaultRootWindow(editor.display())))));
    }
}

FRAMEWORK_TEST(x11_a_parent_that_is_gone_is_a_failed_attach) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    editor.host->detach();
    CHECK(!editor.host->try_attach_to_parent(reinterpret_cast<void*>(std::uintptr_t{1})));
    CHECK(!editor.host->try_attach_to_parent(nullptr));
    CHECK(editor.host->try_attach_to_parent(
        reinterpret_cast<void*>(static_cast<uintptr_t>(editor.daw))));
}

FRAMEWORK_TEST(x11_errors_on_the_daws_connection_stay_its_own) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* probe = editor.add<Probe>({0, 0, 400, 300});
    foreign_errors = 0;
    const auto previous = XSetErrorHandler([](Display*, XErrorEvent*) { return ++foreign_errors; });
    probe->on_click = [&] {
        XMapWindow(display, 1);  // no such window
        XSync(display, False);
    };
    editor.click(100, 100);
    CHECK(foreign_errors == 1);
    XSetErrorHandler(previous);
}

// What another plug-in's copy of the host installs between two of this one's.
XErrorHandler replaced_by_other_copy = nullptr;
int other_copy(Display* display, XErrorEvent* error) {
    static int depth = 0;
    if (depth > 100) return 0;  // this test's stand-in for the stack's end
    ++depth;
    const int result = replaced_by_other_copy(display, error);
    --depth;
    return result;
}

FRAMEWORK_TEST(x11_errors_pass_through_two_plugins_nested_guards) {
    Display* display = open_input_display();
    if (!display) return;
    Editor editor(display);
    auto* probe = editor.add<Probe>({0, 0, 400, 300});
    foreign_errors = 0;
    int clicks = 0;
    const auto previous = XSetErrorHandler([](Display*, XErrorEvent*) { return ++foreign_errors; });
    probe->on_click = [&] {
        if (++clicks == 1) {
            // This copy's pump, the other copy's guard, this copy's pump again.
            replaced_by_other_copy = XSetErrorHandler(&other_copy);
            editor.click(100, 100);
            XSetErrorHandler(replaced_by_other_copy);
        } else {
            XMapWindow(display, 1);  // no such window
            XSync(display, False);
        }
    };
    editor.click(100, 100);
    CHECK(clicks == 2);
    CHECK(foreign_errors == 1);
    XSetErrorHandler(previous);
}

}  // namespace

// `--cases a` runs one case alone: an X error nobody handles ends the process,
// which hides the result of every case after it.
int main(int argc, char** argv) {
    return framework_test::run_all(argc, argv);
}
