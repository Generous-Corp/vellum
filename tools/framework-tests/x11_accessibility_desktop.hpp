#pragma once

// The desktop's side of accessibility, played by a test on its session bus.

#include <vellum/platform/dbus.hpp>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <string>
#include <thread>

namespace framework_test {

using vellum::platform::DBus;

inline constexpr const char* kRoot = "/org/a11y/atspi/accessible/root";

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

}  // namespace framework_test
