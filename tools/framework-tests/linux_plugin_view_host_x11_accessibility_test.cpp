// The X11 editor host and a screen reader. The test plays the desktop: on the
// session bus it owns the names of the accessibility bus and its registry,
// names the session bus as the accessibility bus, and learns the editor's
// address from the editor's own Embed call. It then reads the editor as a
// screen reader does. It needs an X server and a session bus of its own on which
// the desktop's real accessibility service cannot start. CTest gives it that bus:
//
//   xvfb-run -a ctest -R linux-plugin-view-host-x11-accessibility

#include "framework_test.hpp"
#include "x11_accessibility_desktop.hpp"
#include "x11_display.hpp"

#include <vellum/platform/dbus.hpp>
#include <vellum/view/accessibility.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include <X11/Xlib.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace {

using framework_test::Desktop;
using framework_test::kRoot;
using vellum::platform::DBus;
using vellum::view::PluginViewHost;
using vellum::view::View;

constexpr const char* kAccessible = "org.a11y.atspi.Accessible";
constexpr const char* kProperties = "org.freedesktop.DBus.Properties";

struct Slider final : View, vellum::view::AccessibilityValueInterface {
    double value = 0;
    std::function<void()> changed;
    double get_current_value() const override { return value; }
    void set_current_value(double next) override {
        value = next;
        // A copy, because it may destroy this view.
        const auto notify = changed;
        if (notify) notify();
    }
    double get_minimum_value() const override { return 0; }
    double get_maximum_value() const override { return 10; }
};

// A 640x480 window at (30, 20) that holds a 400x300 editor at (60, 40).
class Editor {
public:
    explicit Editor(PluginViewHost::Options::Keyboard keyboard)
        : display_(framework_test::open_x_display()) {
        window = XCreateSimpleWindow(display_, DefaultRootWindow(display_), 30, 20, 640, 480, 0, 0,
                                     0);
        frame_ = XCreateSimpleWindow(display_, window, 60, 40, 400, 300, 0, 0, 0);
        XMapWindow(display_, window);
        XMapWindow(display_, frame_);
        XSync(display_, False);
        root.set_bounds({0, 0, 400, 300});
        PluginViewHost::Options options;
        options.size = {400, 300};
        options.keyboard = keyboard;
        host = PluginViewHost::create(root, options);
        attach();
        // An editor may be filled only once it is attached.
        auto added = std::make_unique<Slider>();
        added->set_access_role(View::AccessRole::slider);
        added->set_access_label("Gain");
        added->set_bounds({20, 30, 200, 24});
        slider = added.get();
        root.add_child(std::move(added));
    }
    ~Editor() {
        host.reset();
        XDestroyWindow(display_, window);
        XCloseDisplay(display_);
    }

    void attach() {
        host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(frame_)));
    }
    void tick() {
        if (!host) return;
        time_ += 0.016;
        host->advance_frame(time_);
    }
    void move_window(int x, int y) {
        XMoveWindow(display_, window, x, y);
        XSync(display_, False);
        tick();
    }

    // Runs a screen reader's call on another thread while the editor ticks. An
    // editor that does not answer fails the call after its own time limit.
    bool ask(const std::function<bool(DBus&)>& call) {
        std::atomic<bool> done{false};
        bool answered = false;
        std::thread reader([&] {
            DBus client;
            answered = client.connect_session() && call(client);
            done = true;
        });
        while (!done) {
            tick();
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
        }
        reader.join();
        return answered;
    }

    Window window = 0;
    View root;
    Slider* slider = nullptr;
    std::unique_ptr<PluginViewHost> host;

private:
    Display* display_;
    Window frame_ = 0;
    double time_ = 0;
};

constexpr int kAnswerMs = 2000;

// Ticks until the editor has connected, for ten seconds at most. Returns its
// name on the bus, or nothing.
std::string connect(Editor& editor, const Desktop& desktop) {
    for (int i = 0; i < 2000 && desktop.editor().empty(); ++i) {
        editor.tick();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    return desktop.editor();
}

// The paths of the views directly under the root.
std::vector<std::string> children(Editor& editor, const std::string& name) {
    std::vector<std::string> paths;
    CHECK(editor.ask([&](DBus& client) {
        return client.call_method(
            name, kRoot, kAccessible, "GetChildren", nullptr,
            [&](DBus::Reader& reply) {
                DBus::Reader list, entry;
                if (!reply.recurse(list)) return;
                while (list.arg_type() != 0 && list.recurse(entry)) {
                    std::string bus, path;
                    entry.read_string(bus);
                    entry.read_string(path);
                    paths.push_back(path);
                    if (!list.next()) break;
                }
            },
            kAnswerMs);
    }));
    return paths;
}

// Whether the bus says, within `ms`, that no connection has this name. A bus
// that does not answer has not said so.
bool leaves_the_bus(const std::string& name, int ms = kAnswerMs) {
    DBus client;
    if (!client.connect_session()) return false;
    for (int waited = 0; waited < ms; waited += 5) {
        bool there = true;
        const bool answered = client.call_method(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
            [&](DBus::Writer& writer) { writer.append_string(name); },
            [&](DBus::Reader& reader) { reader.read_bool(there); });
        if (answered && !there) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    return false;
}

struct Extents {
    int x = -1, y = -1, width = -1, height = -1;
    bool operator==(const Extents&) const = default;
};

Extents on_screen(Editor& editor, const std::string& name, const std::string& path) {
    Extents extents;
    editor.ask([&](DBus& client) {
        return client.call_method(
            name, path, "org.a11y.atspi.Component", "GetExtents",
            [](DBus::Writer& writer) { writer.append_uint32(0); },
            [&](DBus::Reader& reply) {
                DBus::Reader fields;
                if (!reply.recurse(fields)) return;
                fields.read_int32(extents.x);
                fields.read_int32(extents.y);
                fields.read_int32(extents.width);
                fields.read_int32(extents.height);
            },
            kAnswerMs);
    });
    return extents;
}

bool set_value(DBus& client, const std::string& name, const std::string& path, double value) {
    return client.call_method(
        name, path, kProperties, "Set",
        [&](DBus::Writer& writer) {
            writer.append_string("org.a11y.atspi.Value");
            writer.append_string("CurrentValue");
            auto variant = writer.open_variant("d");
            writer.sub(variant).append_double(value);
            writer.close_container(variant);
        },
        nullptr, kAnswerMs);
}

using Keyboard = PluginViewHost::Options::Keyboard;

// Control: a connection that is kept but answers nothing has not left.
FRAMEWORK_TEST(x11_a_silent_connection_is_still_on_the_bus) {
    DBus kept;
    CHECK(kept.connect_session());
    CHECK(!leaves_the_bus(kept.unique_name(), 200));
}

FRAMEWORK_TEST(x11_a_screen_reader_reads_and_moves_an_applications_editor) {
    Desktop desktop;
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    const std::string name = connect(editor, desktop);
    CHECK(!name.empty());
    if (name.empty()) return;
    const auto views = children(editor, name);
    CHECK(views.size() == 1);
    if (views.size() != 1) return;
    CHECK((on_screen(editor, name, views[0]) == Extents{30 + 60 + 20, 20 + 40 + 30, 200, 24}));

    CHECK(editor.ask([&](DBus& client) { return set_value(client, name, views[0], 7); }));
    CHECK(editor.slider->value == 7);

    // The window moves without an event for the editor inside it.
    editor.move_window(130, 220);
    CHECK((on_screen(editor, name, views[0]) == Extents{130 + 60 + 20, 220 + 40 + 30, 200, 24}));
    // Half the size, in the middle of the window: 200x300 at (100, 0). The host
    // lays the views out for it, so the slider asks for its own place.
    editor.slider->set_position(View::Position::absolute);
    editor.slider->set_left(20);
    editor.slider->set_top(60);
    editor.slider->flex().preferred_width = 120;
    editor.slider->flex().preferred_height = 40;
    editor.host->set_design_viewport(400, 600);
    editor.tick();
    const auto placed = editor.slider->bounds();
    CHECK(placed.x == 20 && placed.y == 60 && placed.width == 120 && placed.height == 40);
    CHECK((on_screen(editor, name, views[0]) ==
           Extents{130 + 60 + 100 + 10, 220 + 40 + 30, 60, 20}));

    editor.host->detach();
    CHECK(leaves_the_bus(name));
}

FRAMEWORK_TEST(x11_screen_reader_geometry_includes_display_and_design_scale) {
    Desktop desktop;
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    const std::string name = connect(editor, desktop);
    CHECK(!name.empty());
    if (name.empty()) return;
    const auto views = children(editor, name);
    CHECK(views.size() == 1);
    if (views.size() != 1) return;
    for (float scale : {1.0f, 1.25f, 1.5f, 2.0f}) {
        editor.host->set_scale_factor(scale);
        editor.tick();
        CHECK((on_screen(editor, name, views[0]) == Extents{
            90 + static_cast<int>(std::lround(20 * scale)), 60 + static_cast<int>(std::lround(30 * scale)),
            static_cast<int>(std::lround(200 * scale)), static_cast<int>(std::lround(24 * scale))}));
    }
    editor.slider->set_position(View::Position::absolute);
    editor.slider->set_left(20);
    editor.slider->set_top(60);
    editor.slider->flex().preferred_width = 120;
    editor.slider->flex().preferred_height = 40;
    editor.host->set_design_viewport(400, 600);
    editor.tick();
    CHECK((on_screen(editor, name, views[0]) == Extents{90 + 220, 60 + 60, 120, 40}));
}

FRAMEWORK_TEST(x11_a_plugin_editor_does_not_wait_for_the_accessibility_bus) {
    Desktop desktop;
    CHECK(desktop.ready());
    Editor editor(Keyboard::shared_with_host);
    for (int i = 0; i < 100; ++i) {
        editor.tick();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    CHECK(desktop.connections() == 0);
    CHECK(desktop.editor().empty());
}

FRAMEWORK_TEST(x11_a_slow_desktop_does_not_hold_up_the_editor) {
    using Clock = std::chrono::steady_clock;
    Desktop desktop(std::chrono::milliseconds(2000));
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    editor.host->pump_x_events();  // the first frame may take its time
    Clock::duration longest{};
    for (int i = 0; i < 2000 && desktop.editor().empty(); ++i) {
        const auto start = Clock::now();
        editor.tick();
        longest = std::max(longest, Clock::now() - start);
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    CHECK(!desktop.editor().empty());
    CHECK(longest < std::chrono::milliseconds(1000));
}

// The registry has the editor's call and does not answer it. Then it does, and
// the editor is there to be read.
FRAMEWORK_TEST(x11_a_registry_that_hangs_does_not_hold_up_the_editor) {
    using Clock = std::chrono::steady_clock;
    Desktop desktop({}, std::chrono::milliseconds(2000));
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    editor.host->pump_x_events();  // the first frame may take its time
    Clock::duration longest{};
    for (int i = 0; i < 2000 && desktop.editor().empty(); ++i) {
        const auto start = Clock::now();
        editor.tick();
        longest = std::max(longest, Clock::now() - start);
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    const std::string name = desktop.editor();
    CHECK(!name.empty());
    CHECK(longest < std::chrono::milliseconds(1000));
    if (!name.empty()) CHECK(children(editor, name).size() == 1);
}

// The connection that is being made then goes away with it, so that no screen
// reader waits for an editor that is not there.
FRAMEWORK_TEST(x11_an_editor_may_close_while_the_registry_hangs) {
    Desktop desktop({}, std::chrono::milliseconds(1000));
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    for (int i = 0; i < 20; ++i) {
        editor.tick();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    const auto start = std::chrono::steady_clock::now();
    editor.host->detach();
    CHECK(std::chrono::steady_clock::now() - start < std::chrono::milliseconds(500));
    CHECK(desktop.editor().empty());  // it closed first
    for (int i = 0; i < 1000 && desktop.editor().empty(); ++i)
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    const std::string name = desktop.editor();
    CHECK(!name.empty());
    if (name.empty()) return;
    CHECK(leaves_the_bus(name));
}

FRAMEWORK_TEST(x11_a_screen_readers_change_may_close_the_editor) {
    Desktop desktop;
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    const std::string name = connect(editor, desktop);
    CHECK(!name.empty());
    if (name.empty()) return;
    const auto views = children(editor, name);
    CHECK(views.size() == 1);
    if (views.size() != 1) return;
    editor.slider->changed = [&] { editor.host.reset(); };
    editor.ask([&](DBus& client) { return set_value(client, name, views[0], 3); });
    CHECK(editor.host == nullptr);
    CHECK(editor.slider->value == 3);
}

// As a dialog does that runs its own event loop.
FRAMEWORK_TEST(x11_a_screen_readers_change_may_run_the_editors_timer) {
    Desktop desktop;
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    const std::string name = connect(editor, desktop);
    CHECK(!name.empty());
    if (name.empty()) return;
    const auto views = children(editor, name);
    CHECK(views.size() == 1);
    if (views.size() != 1) return;
    const int connections = desktop.connections();
    editor.slider->changed = [&] {
        for (int i = 0; i < 60; ++i) {
            editor.tick();
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
        }
    };
    editor.ask([&](DBus& client) { return set_value(client, name, views[0], 3); });
    CHECK(editor.slider->value == 3);
    CHECK(desktop.connections() == connections);
    CHECK(desktop.editor() == name);
    CHECK(children(editor, name).size() == 1);

    // A closed editor connects again when it is opened again.
    editor.host->detach();
    CHECK(leaves_the_bus(name));
    editor.attach();
    for (int i = 0; i < 2000 && desktop.editor() == name; ++i) {
        editor.tick();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    CHECK(desktop.editor() != name);
    CHECK(children(editor, desktop.editor()).size() == 1);
}

// An application moves the editor to another place without closing it first.
FRAMEWORK_TEST(x11_a_screen_readers_change_may_move_the_editor) {
    Desktop desktop;
    CHECK(desktop.ready());
    Editor editor(Keyboard::owned);
    const std::string name = connect(editor, desktop);
    CHECK(!name.empty());
    if (name.empty()) return;
    const auto views = children(editor, name);
    CHECK(views.size() == 1);
    if (views.size() != 1) return;
    editor.slider->changed = [&] { editor.attach(); };
    editor.ask([&](DBus& client) { return set_value(client, name, views[0], 3); });
    CHECK(editor.slider->value == 3);
    for (int i = 0; i < 2000 && desktop.editor() == name; ++i) {
        editor.tick();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    CHECK(desktop.editor() != name);
    CHECK(children(editor, desktop.editor()).size() == 1);
}

}  // namespace

int main(int argc, char** argv) {
    Display* const display = framework_test::open_x_display();
    if (!display) {
        std::printf("SKIP no X display (run under xvfb-run)\n");
        return 77;
    }
    if (DBus probe; !DBus::library_available() || !probe.connect_session()) {
        std::printf("SKIP no session bus (run under dbus-run-session)\n");
        return 77;
    }
    return framework_test::run_all(argc, argv);
}
