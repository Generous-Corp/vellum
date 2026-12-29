// The X11 editor host and a screen reader. The test plays the desktop: on the
// session bus it owns the names of the accessibility bus and its registry,
// names the session bus as the accessibility bus, and learns the editor's
// address from the editor's own Embed call. It then reads the editor as a
// screen reader does. It needs an X server and a session bus of its own on which
// the desktop's real accessibility service cannot start. CTest gives it that bus:
//
//   xvfb-run -a ctest -R linux-plugin-view-host-x11-accessibility

#include "framework_test.hpp"
#include "x11_display.hpp"

#include <vellum/platform/dbus.hpp>
#include <vellum/view/accessibility.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include <X11/Xlib.h>

#include <algorithm>
#include <atomic>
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

using vellum::platform::DBus;
using vellum::view::PluginViewHost;
using vellum::view::View;

constexpr const char* kRoot = "/org/a11y/atspi/accessible/root";
constexpr const char* kAccessible = "org.a11y.atspi.Accessible";
constexpr const char* kProperties = "org.freedesktop.DBus.Properties";

// The accessibility bus and its registry, on a thread of their own because the
// editor waits for them. Each may take its time over its first answer.
class Desktop {
public:
    explicit Desktop(std::chrono::milliseconds slow = {}, std::chrono::milliseconds slow_embed = {})
        : slow_(slow), slow_embed_(slow_embed) {
        ready_ =
            step("connect to the session bus", bus_.connect_session()) && own("org.a11y.Bus") &&
            own("org.a11y.atspi.Registry") &&
            step("serve the accessibility bus's address",
                 bus_.register_object("/org/a11y/bus",
                                      [this](DBus::CallContext& call) { return address(call); })) &&
            step("serve the registry", bus_.register_object(kRoot, [this](DBus::CallContext& call) {
                return embed(call);
            }));
        if (ready_)
            thread_ = std::thread([this] {
                while (!stop_) bus_.dispatch(5);
            });
    }
    ~Desktop() {
        stop_ = true;
        if (thread_.joinable()) thread_.join();
    }

    bool ready() const { return ready_; }
    int connections() const { return connections_; }
    std::string editor() const {
        const std::lock_guard lock(mutex_);
        return editor_;
    }

private:
    static bool step(const char* what, bool done) {
        if (!done) std::printf("  the test's desktop could not %s\n", what);
        return done;
    }
    bool own(const char* name) {
        unsigned answer = 0;
        const bool called = bus_.call_method(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
            [&](DBus::Writer& writer) {
                writer.append_string(name);
                writer.append_uint32(4);  // do not queue
            },
            [&](DBus::Reader& reader) { reader.read_uint32(answer); });
        if (called && answer == 1) return true;  // the primary owner
        std::printf("  the test's desktop could not own %s: %s\n", name,
                    answer == 3 ? "another program on this bus has it" : "the bus refused");
        return false;
    }
    bool address(DBus::CallContext& call) {
        if (call.member() != "GetAddress") return false;
        if (connections_++ == 0) std::this_thread::sleep_for(slow_);
        call.reply().append_string(std::getenv("DBUS_SESSION_BUS_ADDRESS"));
        return true;
    }
    bool embed(DBus::CallContext& call) {
        DBus::Reader plug;
        std::string name;
        if (call.member() != "Embed" || !call.args().recurse(plug) || !plug.read_string(name))
            return false;
        std::this_thread::sleep_for(slow_embed_);
        {
            const std::lock_guard lock(mutex_);
            editor_ = name;
        }
        DBus::Writer reply = call.reply();
        auto socket = reply.open_struct();
        DBus::Writer fields = reply.sub(socket);
        fields.append_string(bus_.unique_name());
        fields.append_object_path(kRoot);
        reply.close_container(socket);
        return true;
    }

    DBus bus_;
    const std::chrono::milliseconds slow_;
    const std::chrono::milliseconds slow_embed_;
    bool ready_ = false;
    std::atomic<bool> stop_{false};
    std::atomic<int> connections_{0};
    mutable std::mutex mutex_;
    std::string editor_;
    std::thread thread_;
};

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
    editor.ask([&](DBus& client) {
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
    });
    return paths;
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
    CHECK(children(editor, name).empty());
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
    DBus client;
    CHECK(client.connect_session());
    bool there = true;
    for (int i = 0; i < 400 && there; ++i) {
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
        client.call_method(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
            [&](DBus::Writer& writer) { writer.append_string(name); },
            [&](DBus::Reader& reader) { reader.read_bool(there); });
    }
    CHECK(!there);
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
    CHECK(children(editor, name).empty());
    editor.attach();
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
