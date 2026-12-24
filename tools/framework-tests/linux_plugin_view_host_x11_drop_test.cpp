// Drops from another application on the X11 editor host. The other application
// is a drag source on a connection of its own, which speaks the XDND protocol.
#include "framework_test.hpp"
#include "x11_display.hpp"

#include <vellum/view/drag_drop.hpp>
#include <vellum/view/plugin_view_host.hpp>
#include <vellum/view/view.hpp>

#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <unistd.h>

#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include <cstdint>

namespace {

using vellum::view::DropData;
using vellum::view::PluginViewHost;
using vellum::view::Point;
using vellum::view::View;

// Xvfb resets when its last client leaves and refuses connections meanwhile.
[[maybe_unused]] Display* const keep_server_alive = framework_test::open_x_display();

struct Zone final : View, vellum::view::DropReceiver {
    bool accept_drag(const DropData& data, Point local) override {
        hovering = true;
        hover_type = data.type;
        hover_at = local;
        return true;
    }
    void leave_drag() override { hovering = false; }
    bool accept_drop(const DropData& data, Point local) override {
        dropped = data;
        dropped_at = local;
        // Copies, because the callback may destroy this view.
        const auto notify = on_dropped;
        const bool answer = takes;
        if (notify) notify();
        return answer;
    }
    bool takes = true;
    bool hovering = false;
    DropData::Type hover_type = DropData::Type::custom;
    Point hover_at{}, dropped_at{};
    std::optional<DropData> dropped;
    std::function<void()> on_dropped;
};

// A DAW window at (30, 20) whose frame at (60, 40) holds a 400x300 editor, so
// the editor's corner is at (90, 60) on the screen. The zone is at (100, 80).
class Editor {
public:
    Editor() : display_(framework_test::open_x_display()) {
        window_ = XCreateSimpleWindow(display_, DefaultRootWindow(display_), 30, 20, 640, 480, 0,
                                      0, 0);
        const Window frame = XCreateSimpleWindow(display_, window_, 60, 40, 400, 300, 0, 0, 0);
        XMapWindow(display_, window_);
        XMapWindow(display_, frame);
        XSync(display_, False);
        root.set_bounds({0, 0, 400, 300});
        auto added = std::make_unique<Zone>();
        // By layout, because the host may lay the views out again.
        added->set_position(View::Position::absolute);
        added->set_left(100);
        added->set_top(80);
        added->flex().preferred_width = 200;
        added->flex().preferred_height = 100;
        zone = added.get();
        root.add_child(std::move(added));
        PluginViewHost::Options options;
        options.size = {400, 300};
        host = PluginViewHost::create(root, options);
        host->attach_to_parent(reinterpret_cast<void*>(static_cast<uintptr_t>(frame)));
        host->pump_x_events();
        root.layout_children();
    }
    ~Editor() {
        host.reset();
        XDestroyWindow(display_, window_);
        XCloseDisplay(display_);
    }
    Window window() const {
        return static_cast<Window>(reinterpret_cast<uintptr_t>(host->native_handle()));
    }

    View root;
    Zone* zone = nullptr;
    std::unique_ptr<PluginViewHost> host;

private:
    Display* display_;
    Window window_ = 0;
};

class Source {
public:
    // Offers `types` with one content. Without a content every request fails.
    Source(Editor& editor, std::vector<std::string> types, std::optional<std::string> content)
        : editor_(editor), target_(editor.window()), content_(std::move(content)),
          display_(framework_test::open_x_display()) {
        window_ = XCreateSimpleWindow(display_, DefaultRootWindow(display_), 0, 0, 1, 1, 0, 0, 0);
        for (const auto& type : types) types_.push_back(atom(type.c_str()));
        XChangeProperty(display_, window_, atom("XdndTypeList"), XA_ATOM, 32, PropModeReplace,
                        reinterpret_cast<const unsigned char*>(types_.data()),
                        static_cast<int>(types_.size()));
        XSetSelectionOwner(display_, atom("XdndSelection"), window_, CurrentTime);
        XSync(display_, False);
    }
    ~Source() { XCloseDisplay(display_); }

    // The version of the protocol the editor's window accepts, or 0.
    long target_version() {
        Atom type = None;
        int format = 0;
        unsigned long count = 0, rest = 0;
        unsigned char* data = nullptr;
        XGetWindowProperty(display_, target_, atom("XdndAware"), 0, 1, False, XA_ATOM, &type,
                           &format, &count, &rest, &data);
        const long version = data && count == 1 ? *reinterpret_cast<const long*>(data) : 0;
        if (data) XFree(data);
        return version;
    }
    void enter() {
        const auto inline_type = [&](std::size_t i) {
            return i < types_.size() ? static_cast<long>(types_[i]) : 0L;
        };
        send("XdndEnter", (5L << 24) | (types_.size() > 3 ? 1 : 0), inline_type(0), inline_type(1),
             inline_type(2));
        run();
    }
    // Moves to a point on the screen. Returns whether the editor would take a drop.
    bool move(int x, int y) {
        accepted_.reset();
        send("XdndPosition", 0, (static_cast<long>(x) << 16) | y, CurrentTime,
             static_cast<long>(atom("XdndActionCopy")));
        run([&] { return accepted_.has_value(); });
        return accepted_.value_or(false);
    }
    void leave() {
        send("XdndLeave", 0, 0, 0, 0);
        run();
    }
    // Returns what the editor said about the drop, or nothing if it never did.
    std::optional<bool> drop() {
        send("XdndDrop", 0, CurrentTime, 0, 0);
        run([&] { return finished_.has_value(); });
        return finished_;
    }

private:
    Atom atom(const char* name) { return XInternAtom(display_, name, False); }
    void send(const char* message, long l1, long l2, long l3, long l4) {
        XEvent event{};
        event.xclient.type = ClientMessage;
        event.xclient.window = target_;
        event.xclient.message_type = atom(message);
        event.xclient.format = 32;
        event.xclient.data.l[0] = static_cast<long>(window_);
        event.xclient.data.l[1] = l1;
        event.xclient.data.l[2] = l2;
        event.xclient.data.l[3] = l3;
        event.xclient.data.l[4] = l4;
        XSendEvent(display_, target_, False, NoEventMask, &event);
        XSync(display_, False);
    }
    // Lets both sides handle their messages, until `done` or for a while.
    void run(const std::function<bool()>& done = {}) {
        for (int i = 0; i < (done ? 300 : 20) && !(done && done()); ++i) {
            if (editor_.host) editor_.host->pump_x_events();
            while (XPending(display_)) {
                XEvent event{};
                XNextEvent(display_, &event);
                if (event.type == SelectionRequest) serve(event.xselectionrequest);
                if (event.type != ClientMessage) continue;
                if (event.xclient.message_type == atom("XdndStatus"))
                    accepted_ = (event.xclient.data.l[1] & 1) != 0;
                if (event.xclient.message_type == atom("XdndFinished"))
                    finished_ = (event.xclient.data.l[1] & 1) != 0;
            }
            usleep(5000);
        }
    }
    void serve(const XSelectionRequestEvent& request) {
        XEvent answer{};
        answer.xselection.type = SelectionNotify;
        answer.xselection.requestor = request.requestor;
        answer.xselection.selection = request.selection;
        answer.xselection.target = request.target;
        answer.xselection.time = request.time;
        if (content_) {
            XChangeProperty(display_, request.requestor, request.property, request.target, 8,
                            PropModeReplace,
                            reinterpret_cast<const unsigned char*>(content_->data()),
                            static_cast<int>(content_->size()));
            answer.xselection.property = request.property;
        }
        XSendEvent(display_, request.requestor, False, NoEventMask, &answer);
        XSync(display_, False);
    }

    Editor& editor_;
    const Window target_;
    const std::optional<std::string> content_;
    Display* display_;
    Window window_ = 0;
    std::vector<Atom> types_;
    std::optional<bool> accepted_, finished_;
};

bool no_display() {
    if (keep_server_alive) return false;
    framework_test::skip_case("no X display (run under xvfb-run)");
    return true;
}

FRAMEWORK_TEST(x11_files_dropped_on_a_view_reach_it_where_they_fell) {
    if (no_display()) return;
    Editor editor;
    Source files(editor, {"text/plain", "STRING", "UTF8_STRING", "text/uri-list"},
                 "file:///tmp/a%20kick.wav\r\nfile:///tmp/snare.wav\r\n");
    CHECK(files.target_version() == 5);
    files.enter();
    CHECK(files.move(90 + 100 + 30, 60 + 80 + 20));
    CHECK(editor.zone->hovering);
    CHECK(editor.zone->hover_type == DropData::Type::files);
    CHECK(editor.zone->hover_at.x == 30 && editor.zone->hover_at.y == 20);
    // Beside the zone, and back to another place in it.
    files.move(90 + 10, 60 + 10);
    CHECK(!editor.zone->hovering);
    files.move(90 + 100 + 50, 60 + 80 + 40);
    CHECK(editor.zone->hovering);

    CHECK(files.drop() == true);
    CHECK(!editor.zone->hovering);
    CHECK(editor.zone->dropped.has_value());
    if (!editor.zone->dropped) return;
    CHECK(editor.zone->dropped->type == DropData::Type::files);
    CHECK((editor.zone->dropped->file_paths ==
           std::vector<std::string>{"/tmp/a kick.wav", "/tmp/snare.wav"}));
    CHECK(editor.zone->dropped_at.x == 50 && editor.zone->dropped_at.y == 40);
}

FRAMEWORK_TEST(x11_dropped_text_reaches_the_view) {
    if (no_display()) return;
    Editor editor;
    Source text(editor, {"UTF8_STRING"}, "Größe");
    text.enter();
    CHECK(text.move(220, 160));
    CHECK(editor.zone->hover_type == DropData::Type::text);
    CHECK(text.drop() == true);
    CHECK(editor.zone->dropped && editor.zone->dropped->type == DropData::Type::text &&
          editor.zone->dropped->text == "Größe");
}

// Each one is answered, because the source waits for it.
FRAMEWORK_TEST(x11_a_drop_nobody_takes_is_refused) {
    if (no_display()) return;
    Editor editor;
    {
        Source image(editor, {"image/png"}, "png");
        image.enter();
        CHECK(!image.move(220, 160));
        CHECK(!editor.zone->hovering);
        CHECK(image.drop() == false);
    }
    {
        Source failing(editor, {"text/uri-list"}, std::nullopt);
        failing.enter();
        CHECK(failing.move(220, 160));
        CHECK(failing.drop() == false);
        CHECK(!editor.zone->hovering);
    }
    {
        Source web(editor, {"text/uri-list"}, "https://example.com/\r\n");
        web.enter();
        CHECK(web.move(220, 160));
        CHECK(web.drop() == false);
    }
    CHECK(!editor.zone->dropped);
    editor.zone->takes = false;
    Source file(editor, {"text/uri-list"}, "file:///tmp/kick.wav\r\n");
    file.enter();
    CHECK(file.move(220, 160));
    CHECK(file.drop() == false);
    CHECK(editor.zone->dropped.has_value());
}

FRAMEWORK_TEST(x11_a_drag_that_leaves_or_is_cut_off_ends_the_hover) {
    if (no_display()) return;
    Editor editor;
    Source file(editor, {"text/uri-list"}, "file:///tmp/kick.wav\r\n");
    file.enter();
    CHECK(file.move(220, 160));
    CHECK(editor.zone->hovering);
    file.leave();
    CHECK(!editor.zone->hovering);

    file.enter();
    CHECK(file.move(220, 160));
    CHECK(editor.zone->hovering);
    editor.host->detach();
    CHECK(!editor.zone->hovering);
}

FRAMEWORK_TEST(x11_a_drop_may_close_the_editor) {
    if (no_display()) return;
    for (const bool destroy : {true, false}) {
        Editor editor;
        editor.zone->on_dropped = [&] {
            if (destroy) editor.host.reset();
            else editor.host->detach();
        };
        Source file(editor, {"text/uri-list"}, "file:///tmp/kick.wav\r\n");
        file.enter();
        CHECK(file.move(220, 160));
        CHECK(file.drop() == true);
        CHECK(editor.zone->dropped.has_value());
        CHECK(!editor.host || !editor.host->is_attached());
    }
}

}  // namespace

int main(int argc, char** argv) { return framework_test::run_all(argc, argv); }
