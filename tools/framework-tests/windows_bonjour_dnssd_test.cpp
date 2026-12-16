// The Windows Bonjour backend driven through its DNS-SD seam (bonjour_dnssd.hpp)
// by a fake that records every call: browse, resolve, registration, callbacks,
// TXT limits and decoding, teardown while a reply is being processed or while
// the worker waits, teardown from inside the backend's own callbacks, and a
// callback that restarts browsing while its old browse still has replies to
// dispatch. The fake marks a deallocated reference dead and counts any later
// use of it.
//
// timing-stress-exempt: the clocks only bound waits (a 5 s give-up, the fake's
// wait timeout) and give workers a moment to block; every check holds however
// long anything takes, and a slow machine only makes a case wait longer.

#include "framework_test.hpp"

#include <cstring>
#include <stdexcept>

#define REQUIRE(...)                                                           \
    do {                                                                       \
        if (!(__VA_ARGS__)) {                                                  \
            ::framework_test::record_failure(#__VA_ARGS__, __FILE__, __LINE__); \
            throw std::runtime_error("REQUIRE failed");                        \
        }                                                                      \
    } while (false)

#include "bonjour_dnssd.hpp"

#include <vellum/events/service_discovery.hpp>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>


namespace {

using namespace vellum::events;
using namespace vellum::events::detail::dnssd;
using namespace std::chrono_literals;

// The fake's reference. The backend holds it only as an opaque DNSServiceRef.
struct FakeRef {
    std::string kind;
    bool live = true;
    int deallocations = 0;
    void* context = nullptr;
    DNSServiceBrowseReply browse = nullptr;
    DNSServiceResolveReply resolve = nullptr;
    std::deque<std::function<void(FakeRef*)>> pending;
};

FakeRef* fake(DNSServiceRef ref) { return reinterpret_cast<FakeRef*>(ref); }
DNSServiceRef handle(FakeRef* ref) { return reinterpret_cast<DNSServiceRef>(ref); }

struct Registration {
    std::string name, type;
    unsigned char port[2] = {0, 0};
    std::vector<unsigned char> txt;
};

// The fake dnssd.dll. Its entry points are plain functions, so its state is global.
struct Fake {
    std::mutex mutex;
    std::condition_variable changed;
    std::vector<std::unique_ptr<FakeRef>> refs;
    std::vector<Registration> registrations;
    int uses_after_free = 0;
    bool refuse_browse = false;
    // A reply being processed holds here until released.
    bool hold_processing = false, holding = false;
    std::string host = "studio.local.";
    std::uint16_t port = 4242;
    std::vector<unsigned char> txt = {3, 'k', '=', 'v'};
    // How many replies one resolve dispatches in a single process call, each
    // on the next port (a re-announce the owner reports as found again).
    int resolve_replies = 1;

    void reset() {
        std::lock_guard<std::mutex> lock(mutex);
        refs.clear();
        registrations.clear();
        uses_after_free = 0;
        refuse_browse = hold_processing = holding = false;
        txt = {3, 'k', '=', 'v'};
        resolve_replies = 1;
    }
    std::vector<FakeRef*> all(const std::string& kind) {
        std::lock_guard<std::mutex> lock(mutex);
        std::vector<FakeRef*> out;
        for (auto& ref : refs)
            if (ref->kind == kind)
                out.push_back(ref.get());
        return out;
    }
    bool released(FakeRef* ref) {
        std::lock_guard<std::mutex> lock(mutex);
        return !ref->live;
    }
    // Queue one process call on `ref` that dispatches a browse reply for each
    // of `names`, as one read of the daemon's socket can.
    void browse_batch(FakeRef* ref, bool add, std::vector<std::string> names) {
        std::lock_guard<std::mutex> lock(mutex);
        ref->pending.push_back([add, names](FakeRef* r) {
            for (const std::string& name : names)
                r->browse(handle(r), add ? kDNSServiceFlagsAdd : 0, 1, kDNSServiceErr_NoError, name.c_str(),
                          "_studio._tcp.", "local.", r->context);
        });
        changed.notify_all();
    }
    FakeRef* make(const std::string& kind, void* context) {
        refs.push_back(std::make_unique<FakeRef>());
        refs.back()->kind = kind;
        refs.back()->context = context;
        return refs.back().get();
    }
    FakeRef* find(const std::string& kind) {
        std::lock_guard<std::mutex> lock(mutex);
        for (auto& ref : refs)
            if (ref->kind == kind)
                return ref.get();
        return nullptr;
    }
    int count(const std::string& kind) {
        std::lock_guard<std::mutex> lock(mutex);
        int n = 0;
        for (auto& ref : refs)
            n += ref->kind == kind;
        return n;
    }
    // Every reference deallocated exactly once and never used afterwards.
    bool all_released_once() {
        std::lock_guard<std::mutex> lock(mutex);
        for (auto& ref : refs)
            if (ref->live || ref->deallocations != 1)
                return false;
        return uses_after_free == 0;
    }
    void browse_event(bool add, const std::string& name) {
        FakeRef* ref = find("browse");
        std::lock_guard<std::mutex> lock(mutex);
        ref->pending.push_back([add, name](FakeRef* r) {
            r->browse(handle(r), add ? kDNSServiceFlagsAdd : 0, 1, kDNSServiceErr_NoError, name.c_str(), "_studio._tcp.",
                      "local.", r->context);
        });
        changed.notify_all();
    }
};

Fake g;

DNSServiceErrorType VELLUM_DNSSD_API fake_browse(DNSServiceRef* out, DNSServiceFlags, std::uint32_t, const char*,
                                                 const char*, DNSServiceBrowseReply reply, void* context) {
    std::lock_guard<std::mutex> lock(g.mutex);
    if (g.refuse_browse)
        return -65537;
    FakeRef* ref = g.make("browse", context);
    ref->browse = reply;
    *out = handle(ref);
    return kDNSServiceErr_NoError;
}

DNSServiceErrorType VELLUM_DNSSD_API fake_resolve(DNSServiceRef* out, DNSServiceFlags, std::uint32_t,
                                                  const char*, const char*, const char*,
                                                  DNSServiceResolveReply reply, void* context) {
    std::lock_guard<std::mutex> lock(g.mutex);
    FakeRef* ref = g.make("resolve", context);
    ref->resolve = reply;
    *out = handle(ref);
    const std::string host = g.host;
    const std::uint16_t first_port = g.port;
    const int replies = g.resolve_replies;
    const std::vector<unsigned char> txt = g.txt;
    ref->pending.push_back([host, first_port, replies, txt](FakeRef* r) {
        for (int i = 0; i < replies; ++i) {
            const auto p = static_cast<std::uint16_t>(first_port + i);
            const unsigned char be[2] = {static_cast<unsigned char>(p >> 8), static_cast<unsigned char>(p)};
            std::uint16_t port = 0;
            std::memcpy(&port, be, 2);
            r->resolve(handle(r), 0, 1, kDNSServiceErr_NoError, "studio._studio._tcp.local.", host.c_str(), port,
                       static_cast<std::uint16_t>(txt.size()), txt.data(), r->context);
        }
    });
    return kDNSServiceErr_NoError;
}

DNSServiceErrorType VELLUM_DNSSD_API fake_register(DNSServiceRef* out, DNSServiceFlags, std::uint32_t,
                                                   const char* name, const char* type, const char*, const char*,
                                                   std::uint16_t port, std::uint16_t txt_len, const void* txt,
                                                   DNSServiceRegisterReply, void*) {
    std::lock_guard<std::mutex> lock(g.mutex);
    Registration r;
    r.name = name;
    r.type = type;
    std::memcpy(r.port, &port, 2);
    const auto* bytes = static_cast<const unsigned char*>(txt);
    r.txt.assign(bytes, bytes + (bytes ? txt_len : 0));
    g.registrations.push_back(r);
    *out = handle(g.make("register", nullptr));
    return kDNSServiceErr_NoError;
}

DNSServiceErrorType VELLUM_DNSSD_API fake_process(DNSServiceRef raw) {
    FakeRef* ref = fake(raw);
    std::function<void(FakeRef*)> event;
    {
        std::lock_guard<std::mutex> lock(g.mutex);
        if (!ref->live) {
            ++g.uses_after_free;
            return -65563;
        }
        if (ref->pending.empty())
            return kDNSServiceErr_NoError;
        event = std::move(ref->pending.front());
        ref->pending.pop_front();
    }
    event(ref);
    std::unique_lock<std::mutex> lock(g.mutex);
    if (g.hold_processing && ref->kind == "browse") {
        g.holding = true;
        g.changed.notify_all();
        g.changed.wait(lock, [] { return !g.hold_processing; });
        g.holding = false;
    }
    if (!ref->live)
        ++g.uses_after_free; // freed while its reply was being processed
    return kDNSServiceErr_NoError;
}

void VELLUM_DNSSD_API fake_deallocate(DNSServiceRef raw) {
    FakeRef* ref = fake(raw);
    std::lock_guard<std::mutex> lock(g.mutex);
    ref->live = false;
    ++ref->deallocations;
    g.changed.notify_all();
}

int fake_wait(DNSServiceRef raw, int timeout_ms) {
    FakeRef* ref = fake(raw);
    std::unique_lock<std::mutex> lock(g.mutex);
    const bool ready = g.changed.wait_for(lock, std::chrono::milliseconds(timeout_ms),
                                          [ref] { return !ref->live || !ref->pending.empty(); });
    if (!ref->live) {
        ++g.uses_after_free; // waited on after it was freed
        return -1;
    }
    return ready ? 1 : 0;
}

std::unique_ptr<NetworkServiceDiscovery::Backend> fake_backend() {
    g.reset();
    Api api;
    api.DNSServiceBrowse = &fake_browse;
    api.DNSServiceResolve = &fake_resolve;
    api.DNSServiceRegister = &fake_register;
    api.DNSServiceProcessResult = &fake_process;
    api.DNSServiceRefDeallocate = &fake_deallocate;
    api.wait_readable = &fake_wait;
    api.address_of = [](const std::string& host) { return host == "studio.local." ? "192.0.2.7" : ""; };
    return make_backend(std::move(api), nullptr);
}

template <class Pred>
bool eventually(Pred pred) {
    const auto give_up = std::chrono::steady_clock::now() + 5s;
    while (!pred()) {
        if (std::chrono::steady_clock::now() > give_up)
            return false;
        std::this_thread::sleep_for(2ms);
    }
    return true;
}

struct Seen {
    std::mutex mutex;
    std::vector<std::pair<ServiceDiscoveryAction, NetworkServiceDiscovery::Service>> events;
    std::size_t size() {
        std::lock_guard<std::mutex> lock(mutex);
        return events.size();
    }
};

FRAMEWORK_TEST(a_found_service_is_resolved_and_a_removed_one_is_reported_lost) {
    Seen seen;
    auto browser = ServiceBrowser::with_backend(
        fake_backend(), "_studio._tcp.",
        [&](ServiceDiscoveryAction action, const NetworkServiceDiscovery::Service& svc) {
            std::lock_guard<std::mutex> lock(seen.mutex);
            seen.events.emplace_back(action, svc);
        });
    REQUIRE(g.count("browse") == 1);
    g.browse_event(true, "Studio");
    REQUIRE(eventually([&] { return seen.size() == 1; }));
    {
        const auto& [action, svc] = seen.events[0];
        CHECK(action == ServiceDiscoveryAction::ServiceFound);
        CHECK(svc.name == "Studio");
        CHECK(svc.type == "_studio._tcp.");
        CHECK(svc.hostname == "studio.local.");
        CHECK(svc.address == "192.0.2.7");
        CHECK(svc.port == 4242);
        CHECK(svc.txt_records.size() == 1 && svc.txt_records.at("k") == "v");
    }
    CHECK(g.count("resolve") == 1);
    g.browse_event(false, "Studio");
    REQUIRE(eventually([&] { return seen.size() == 2; }));
    CHECK(seen.events[1].first == ServiceDiscoveryAction::ServiceLost);
    CHECK(seen.events[1].second.name == "Studio");
    browser.reset();
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(a_registration_carries_its_name_type_port_and_txt_record) {
    auto publisher = ServicePublisher::with_backend(fake_backend(), "Studio", "_studio._tcp.", 4242,
                                                    {{"a", "1"}});
    REQUIRE(publisher->is_published());
    REQUIRE(g.registrations.size() == 1);
    const Registration& r = g.registrations[0];
    CHECK(r.name == "Studio");
    CHECK(r.type == "_studio._tcp.");
    CHECK(r.port[0] == 0x10 && r.port[1] == 0x92); // 4242, network order
    CHECK((r.txt == std::vector<unsigned char>{3, 'a', '=', '1'}));
    publisher.reset();
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(a_refused_browse_starts_nothing) {
    auto backend = fake_backend();
    g.refuse_browse = true;
    NetworkServiceDiscovery nsd;
    backend->browse("_studio._tcp.", nsd);
    CHECK(g.count("browse") == 0);
    backend.reset();
    CHECK(g.all_released_once());
}

// One entry of `bytes` bytes on the wire (its length byte included), keyed `key`.
void add_entry(NetworkServiceDiscovery::TxtRecords& txt, const std::string& key, std::size_t bytes) {
    txt.emplace(key, std::string(bytes - 1 - key.size() - 1, 'x'));
}

NetworkServiceDiscovery::TxtRecords txt_of_size(std::size_t total) {
    NetworkServiceDiscovery::TxtRecords txt;
    int n = 0;
    for (std::size_t i = 0; i < total / 256; ++i)
        add_entry(txt, std::to_string(1000 + n++), 256);
    if (total % 256 != 0)
        add_entry(txt, std::to_string(1000 + n++), total % 256);
    return txt;
}

FRAMEWORK_TEST(a_txt_record_is_limited_to_what_its_16_bit_length_can_say) {
    std::vector<unsigned char> bytes;
    REQUIRE(encode_txt_record(txt_of_size(kMaxTxtRecordBytes), bytes));
    CHECK(bytes.size() == 65535);
    CHECK(!encode_txt_record(txt_of_size(kMaxTxtRecordBytes + 1), bytes));

    auto backend = fake_backend();
    CHECK(backend->register_service("Studio", "_studio._tcp.", 1, txt_of_size(65535)));
    REQUIRE(g.registrations.size() == 1);
    CHECK(g.registrations[0].txt.size() == 65535);
    CHECK(!backend->register_service("Studio", "_studio._tcp.", 1, txt_of_size(65536)));
    CHECK(g.registrations.size() == 1); // never handed to DNSServiceRegister
    backend.reset();
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(stopping_while_a_reply_is_processed_frees_the_reference_after_it) {
    std::atomic<int> found{0};
    auto browser = ServiceBrowser::with_backend(fake_backend(), "_studio._tcp.",
                                                [&](ServiceDiscoveryAction, const auto&) { ++found; });
    {
        std::lock_guard<std::mutex> lock(g.mutex);
        g.hold_processing = true;
    }
    g.browse_event(true, "Studio");
    {
        std::unique_lock<std::mutex> lock(g.mutex);
        REQUIRE(g.changed.wait_for(lock, 5s, [] { return g.holding; }));
    }
    std::thread stopper([&] { browser.reset(); });
    std::this_thread::sleep_for(50ms);
    FakeRef* ref = g.find("browse");
    {
        std::lock_guard<std::mutex> lock(g.mutex);
        CHECK(ref->live); // still being processed: not freed under it
        g.hold_processing = false;
        g.changed.notify_all();
    }
    stopper.join();
    CHECK(found == 1);
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(stopping_while_the_worker_waits_frees_the_reference_once_it_returns) {
    auto backend = fake_backend();
    NetworkServiceDiscovery nsd;
    backend->browse("_studio._tcp.", nsd);
    REQUIRE(backend->register_service("Studio", "_studio._tcp.", 4242));
    std::this_thread::sleep_for(20ms); // both workers now wait for a reply
    backend->stop();
    backend->unregister_service();
    CHECK(g.count("browse") == 1 && g.count("register") == 1);
    CHECK(g.all_released_once());
    backend.reset();
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(a_callback_may_stop_or_restart_its_own_browse) {
    NetworkServiceDiscovery* nsd = nullptr;
    std::atomic<int> calls{0};
    auto browser = ServiceBrowser::with_backend(fake_backend(), "_studio._tcp.",
                                                [&](ServiceDiscoveryAction, const auto&) {
                                                    if (++calls == 1)
                                                        nsd->stop(); // from the browse worker
                                                });
    nsd = &browser->nsd();
    g.browse_event(true, "Studio");
    REQUIRE(eventually([&] { return calls == 1; }));
    REQUIRE(eventually([&] {
        std::lock_guard<std::mutex> lock(g.mutex);
        return !g.refs[0]->live;
    }));
    // A new browse works after that stop, and its callback may stop it too.
    nsd->browse("_studio._tcp.");
    REQUIRE(g.count("browse") == 2);
    calls = 0;
    FakeRef* second = g.all("browse").back();
    g.browse_batch(second, true, {"Studio B"});
    REQUIRE(eventually([&] { return calls == 1; }));
    // The callback stopped that browse from its own worker, which then ends
    // detached; wait for it to free its reference before tearing down.
    REQUIRE(eventually([&] { return g.released(second); }));
    browser.reset();
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(a_callback_may_destroy_the_browser_that_owns_the_backend) {
    // Destroying the owning ServiceBrowser from notify_service_found runs the
    // backend's destructor on the browse worker. That must neither terminate
    // (a joinable std::thread destroyed) nor leave the worker using freed state.
    std::atomic<int> calls{0};
    std::unique_ptr<ServiceBrowser> browser;
    browser = ServiceBrowser::with_backend(fake_backend(), "_studio._tcp.",
                                           [&](ServiceDiscoveryAction, const auto&) {
                                               ++calls;
                                               browser.reset(); // from the browse worker
                                           });
    g.browse_event(true, "Studio");
    REQUIRE(eventually([&] { return calls == 1; }));
    // The detached worker finishes on its own and frees every reference once.
    REQUIRE(eventually([&] { return g.all_released_once(); }));
    CHECK(g.count("browse") == 1 && g.count("resolve") == 1);
}

FRAMEWORK_TEST(a_lost_callback_may_destroy_the_browser_that_owns_the_backend) {
    std::atomic<int> calls{0};
    std::unique_ptr<ServiceBrowser> browser;
    browser = ServiceBrowser::with_backend(fake_backend(), "_studio._tcp.",
                                           [&](ServiceDiscoveryAction action, const auto&) {
                                               ++calls;
                                               if (action == ServiceDiscoveryAction::ServiceLost)
                                                   browser.reset();
                                           });
    g.browse_event(true, "Studio");
    REQUIRE(eventually([&] { return calls == 1; }));
    g.browse_event(false, "Studio");
    REQUIRE(eventually([&] { return calls == 2; }));
    REQUIRE(eventually([&] { return g.all_released_once(); }));
}

struct Names {
    std::mutex mutex;
    std::vector<std::string> names;
    void add(const std::string& name) {
        std::lock_guard<std::mutex> lock(mutex);
        names.push_back(name);
    }
    std::size_t count(const std::string& name) {
        std::lock_guard<std::mutex> lock(mutex);
        std::size_t n = 0;
        for (const auto& seen : names)
            n += seen == name;
        return n;
    }
};

FRAMEWORK_TEST(a_callback_that_restarts_browsing_gets_no_more_replies_from_the_old_browse) {
    // One process call on the old browse dispatches two found replies. The
    // first one's callback restarts browsing on the same owner; the second,
    // still dispatched by the old worker, belongs to the browse that was
    // replaced and must not reach the owner, neither as a browse reply nor
    // through the resolve it would start.
    Names seen;
    NetworkServiceDiscovery* nsd = nullptr;
    auto browser = ServiceBrowser::with_backend(fake_backend(), "_studio._tcp.",
                                                [&](ServiceDiscoveryAction, const NetworkServiceDiscovery::Service& svc) {
                                                    seen.add(svc.name);
                                                    if (svc.name == "Restart")
                                                        nsd->browse("_studio._tcp."); // from the old worker
                                                });
    nsd = &browser->nsd();
    FakeRef* old_browse = g.find("browse");
    REQUIRE(old_browse != nullptr);
    g.browse_batch(old_browse, true, {"Restart", "Stale"});
    REQUIRE(eventually([&] { return seen.count("Restart") == 1; }));
    REQUIRE(eventually([&] { return g.released(old_browse); }));
    // The replacement browse delivers normally.
    REQUIRE(g.count("browse") == 2);
    FakeRef* new_browse = g.all("browse").back();
    g.browse_batch(new_browse, true, {"Fresh"});
    REQUIRE(eventually([&] { return seen.count("Fresh") == 1; }));
    CHECK(seen.count("Stale") == 0);
    CHECK(g.count("resolve") == 2); // "Restart" and "Fresh"; nothing was resolved for "Stale"
    browser.reset();
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(a_resolve_reply_after_its_callback_restarted_browsing_is_dropped) {
    // One resolve dispatches two replies (the second a re-announce on a new
    // port). The first one's callback restarts browsing, so the second belongs
    // to the replaced browse and must not reach the owner.
    std::atomic<int> found{0};
    std::atomic<int> last_port{0};
    NetworkServiceDiscovery* nsd = nullptr;
    auto backend = fake_backend();
    g.resolve_replies = 2;
    auto browser = ServiceBrowser::with_backend(std::move(backend), "_studio._tcp.",
                                                [&](ServiceDiscoveryAction, const NetworkServiceDiscovery::Service& svc) {
                                                    last_port = svc.port;
                                                    if (++found == 1)
                                                        nsd->browse("_studio._tcp.");
                                                });
    nsd = &browser->nsd();
    FakeRef* old_browse = g.find("browse");
    REQUIRE(old_browse != nullptr);
    g.browse_batch(old_browse, true, {"Studio"});
    REQUIRE(eventually([&] { return g.released(old_browse); }));
    CHECK(found == 1);
    CHECK(last_port == 4242); // the 4243 re-announce was dropped
    browser.reset();
    CHECK(g.all_released_once());
}

FRAMEWORK_TEST(an_empty_txt_string_or_an_empty_key_carries_no_attribute) {
    Seen seen;
    auto backend = fake_backend();
    // The one-byte record for "no TXT data", an entry with an empty key, and
    // one real attribute.
    g.txt = {0, 2, '=', 'x', 3, 'k', '=', 'v'};
    auto browser = ServiceBrowser::with_backend(
        std::move(backend), "_studio._tcp.",
        [&](ServiceDiscoveryAction action, const NetworkServiceDiscovery::Service& svc) {
            std::lock_guard<std::mutex> lock(seen.mutex);
            seen.events.emplace_back(action, svc);
        });
    g.browse_event(true, "Studio");
    REQUIRE(eventually([&] { return seen.size() == 1; }));
    {
        std::lock_guard<std::mutex> lock(seen.mutex);
        const auto& txt = seen.events[0].second.txt_records;
        CHECK(txt.size() == 1);
        CHECK(txt.count("k") == 1 && txt.at("k") == "v");
        CHECK(txt.count("") == 0);
    }
    browser.reset();
    CHECK(g.all_released_once());
}

} // namespace

int main() { return framework_test::run_all(); }
