// Bonjour SDK backend for NetworkServiceDiscovery (Windows).
//
// Apple ships the Bonjour SDK for Windows under a click-through Apple ID
// license; it installs `dnssd.dll`, which exports the same DNSServiceBrowse /
// DNSServiceResolve / DNSServiceRegister surface as <dns_sd.h> on macOS. The
// backend differs from the macOS one in three ways:
//
//   1. The DLL is resolved at run time via `vellum::runtime::DynamicLibrary`,
//      so the framework builds and runs on Windows machines that have never
//      had the Bonjour SDK installed: `install_default_backend()` returns
//      false there.
//   2. Each reference gets a worker thread that waits for the reference's
//      socket to turn readable and then calls DNSServiceProcessResult.
//   3. It does not include <dns_sd.h>; bonjour_dnssd.hpp declares the few
//      DNS-SD types and constants it uses, and the calls go through that
//      header's seam so tests can drive the backend with a fake.
//
// Lifetimes: a worker owns its reference and deallocates it when its loop
// ends, so no call can reach a freed reference. Everything a worker touches
// lives in BonjourCore, which each worker thread co-owns, so the backend
// handed to the caller may be destroyed from inside one of the worker's own
// callbacks. Stopping from another thread joins the worker; stopping from
// inside the worker's own callback tells it to finish and detaches the thread,
// which then ends on its own while still holding the core (and the DLL).

#include "bonjour_dnssd.hpp"

#include <atomic>
#include <cstring>
#include <mutex>
#include <memory>
#include <string_view>
#include <thread>
#include <utility>

namespace vellum::events::detail::dnssd {

namespace {

// How long a worker waits for a reply before it checks whether it should stop.
constexpr int kWaitMs = 250;
// How long a browse waits for the resolve it starts for a found service.
constexpr int kResolveWaitMs = 2000;

std::uint16_t to_network_order(std::uint16_t value) {
    const unsigned char bytes[2] = {static_cast<unsigned char>(value >> 8),
                                    static_cast<unsigned char>(value & 0xFF)};
    std::uint16_t out = 0;
    std::memcpy(&out, bytes, sizeof out);
    return out;
}

std::uint16_t from_network_order(std::uint16_t value) {
    unsigned char bytes[2];
    std::memcpy(bytes, &value, sizeof bytes);
    return static_cast<std::uint16_t>((bytes[0] << 8) | bytes[1]);
}

NetworkServiceDiscovery::TxtRecords decode_txt_record(const unsigned char* txt, std::uint16_t len) {
    NetworkServiceDiscovery::TxtRecords out;
    if (!txt || len == 0)
        return out;
    std::size_t i = 0;
    while (i < len) {
        const std::size_t entry_len = txt[i++];
        if (i + entry_len > len)
            break;
        const std::string entry(reinterpret_cast<const char*>(txt + i), entry_len);
        i += entry_len;
        const auto eq = entry.find('=');
        if (eq == std::string::npos)
            out.emplace(entry, std::string{});
        else
            out.emplace(entry.substr(0, eq), entry.substr(eq + 1));
    }
    return out;
}

class BonjourCore final : public std::enable_shared_from_this<BonjourCore> {
  public:
    BonjourCore(Api api, std::shared_ptr<void> keep_alive)
        : api_(std::move(api)), keep_alive_(std::move(keep_alive)) {}

    // Stop both workers. Safe from a worker's own callback.
    void shutdown() {
        stop_browse();
        unregister_service();
    }

    void browse(std::string_view service_type, NetworkServiceDiscovery& owner) {
        stop_browse();
        std::lock_guard<std::mutex> lock(mutex_);
        owner_ = &owner;
        browse_type_.assign(service_type);
        DNSServiceRef ref = nullptr;
        const DNSServiceErrorType err =
            api_.DNSServiceBrowse(&ref, /*flags*/ 0, kDNSServiceInterfaceIndexAny, browse_type_.c_str(),
                                  /*domain*/ nullptr, &BonjourCore::browse_callback, this);
        if (err != kDNSServiceErr_NoError || ref == nullptr) {
            owner_ = nullptr;
            return;
        }
        browse_ = start_worker(ref);
    }

    void stop() { stop_browse(); }

    bool register_service(std::string_view name, std::string_view type, std::uint16_t port) {
        return register_service(name, type, port, NetworkServiceDiscovery::TxtRecords{});
    }

    bool register_service(std::string_view name, std::string_view type, std::uint16_t port,
                          const NetworkServiceDiscovery::TxtRecords& txt) {
        unregister_service();
        std::vector<unsigned char> txt_record;
        if (!encode_txt_record(txt, txt_record))
            return false;
        const std::string name_str(name);
        const std::string type_str(type);
        DNSServiceRef ref = nullptr;
        const DNSServiceErrorType err = api_.DNSServiceRegister(
            &ref, /*flags*/ 0, kDNSServiceInterfaceIndexAny, name_str.c_str(), type_str.c_str(),
            /*domain*/ nullptr, /*host*/ nullptr, to_network_order(port),
            static_cast<std::uint16_t>(txt_record.size()), txt_record.empty() ? nullptr : txt_record.data(),
            /*callback*/ nullptr, /*context*/ nullptr);
        if (err != kDNSServiceErr_NoError || ref == nullptr)
            return false;
        std::lock_guard<std::mutex> lock(mutex_);
        register_ = start_worker(ref);
        return true;
    }

    void unregister_service() {
        std::unique_ptr<Worker> worker;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            worker = std::move(register_);
        }
        finish(std::move(worker));
    }

  private:
    // One reference and the thread processing its replies.
    struct Worker {
        std::shared_ptr<std::atomic<bool>> running = std::make_shared<std::atomic<bool>>(true);
        std::thread thread;
    };

    std::unique_ptr<Worker> start_worker(DNSServiceRef ref) {
        auto worker = std::make_unique<Worker>();
        // The thread co-owns the core and its running flag, so neither can go
        // away under it, whoever destroys the backend or the worker record.
        worker->thread = std::thread([core = shared_from_this(), ref, running = worker->running] {
            core->process_loop(ref, running.get());
        });
        return worker;
    }

    void stop_browse() {
        std::unique_ptr<Worker> worker;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            worker = std::move(browse_);
            owner_ = nullptr;
        }
        finish(std::move(worker));
    }

    // Stop `worker`; its loop deallocates the reference as it ends. From the
    // worker's own thread (a callback stopping its own browse, or destroying
    // the backend) the thread cannot join itself, so it is detached: it ends
    // when the callback returns, holding the core until then.
    void finish(std::unique_ptr<Worker> worker) {
        if (!worker)
            return;
        worker->running->store(false);
        if (worker->thread.get_id() == std::this_thread::get_id()) {
            worker->thread.detach();
            return;
        }
        worker->thread.join();
    }

    void process_loop(DNSServiceRef ref, std::atomic<bool>* running) {
        while (running->load()) {
            const int ready = api_.wait_readable(ref, kWaitMs);
            if (ready < 0)
                break;
            if (ready > 0 && api_.DNSServiceProcessResult(ref) != kDNSServiceErr_NoError)
                break;
        }
        api_.DNSServiceRefDeallocate(ref);
    }

    NetworkServiceDiscovery* current_owner() {
        std::lock_guard<std::mutex> lock(mutex_);
        return owner_;
    }

    struct ResolveContext {
        BonjourCore* self = nullptr;
        std::string name;
        std::string type;
    };

    static void VELLUM_DNSSD_API browse_callback(DNSServiceRef /*ref*/, DNSServiceFlags flags,
                                                 std::uint32_t interface_index, DNSServiceErrorType err,
                                                 const char* name, const char* type, const char* domain,
                                                 void* context) {
        if (err != kDNSServiceErr_NoError || !name || !type)
            return;
        auto* self = static_cast<BonjourCore*>(context);
        NetworkServiceDiscovery* owner = self->current_owner();
        if (!owner)
            return;
        if ((flags & kDNSServiceFlagsAdd) == 0) {
            NetworkServiceDiscovery::Service svc;
            svc.name = name;
            svc.type = type;
            owner->notify_service_lost(svc);
            return;
        }
        ResolveContext ctx{self, name, type};
        DNSServiceRef resolve_ref = nullptr;
        const DNSServiceErrorType rerr =
            self->api_.DNSServiceResolve(&resolve_ref, /*flags*/ 0, interface_index, name, type, domain,
                                         &BonjourCore::resolve_callback, &ctx);
        if (rerr != kDNSServiceErr_NoError || resolve_ref == nullptr)
            return;
        if (self->api_.wait_readable(resolve_ref, kResolveWaitMs) > 0)
            self->api_.DNSServiceProcessResult(resolve_ref);
        self->api_.DNSServiceRefDeallocate(resolve_ref);
    }

    static void VELLUM_DNSSD_API resolve_callback(DNSServiceRef /*ref*/, DNSServiceFlags /*flags*/,
                                                  std::uint32_t /*interface_index*/, DNSServiceErrorType err,
                                                  const char* /*fullname*/, const char* host_target,
                                                  std::uint16_t port_network_order, std::uint16_t txt_len,
                                                  const unsigned char* txt_record, void* context) {
        auto* ctx = static_cast<ResolveContext*>(context);
        if (err != kDNSServiceErr_NoError || !ctx || !ctx->self)
            return;
        NetworkServiceDiscovery* owner = ctx->self->current_owner();
        if (!owner)
            return;
        NetworkServiceDiscovery::Service svc;
        svc.name = ctx->name;
        svc.type = ctx->type;
        svc.hostname = host_target ? host_target : "";
        svc.port = from_network_order(port_network_order);
        svc.txt_records = decode_txt_record(txt_record, txt_len);
        if (!svc.hostname.empty() && ctx->self->api_.address_of)
            svc.address = ctx->self->api_.address_of(svc.hostname);
        owner->notify_service_found(svc);
    }

    Api api_;
    std::shared_ptr<void> keep_alive_;

    std::mutex mutex_;
    NetworkServiceDiscovery* owner_ = nullptr;
    std::string browse_type_;
    std::unique_ptr<Worker> browse_;
    std::unique_ptr<Worker> register_;
};

// The Backend the caller owns: a handle on the core that stops it on destruction.
class BonjourBackend final : public NetworkServiceDiscovery::Backend {
  public:
    BonjourBackend(Api api, std::shared_ptr<void> keep_alive)
        : core_(std::make_shared<BonjourCore>(std::move(api), std::move(keep_alive))) {}

    ~BonjourBackend() override { core_->shutdown(); }

    void browse(std::string_view service_type, NetworkServiceDiscovery& owner) override {
        core_->browse(service_type, owner);
    }
    void stop() override { core_->stop(); }
    bool register_service(std::string_view name, std::string_view type, std::uint16_t port) override {
        return core_->register_service(name, type, port);
    }
    bool register_service(std::string_view name, std::string_view type, std::uint16_t port,
                          const NetworkServiceDiscovery::TxtRecords& txt) override {
        return core_->register_service(name, type, port, txt);
    }
    void unregister_service() override { core_->unregister_service(); }

  private:
    std::shared_ptr<BonjourCore> core_;
};

} // namespace

bool encode_txt_record(const NetworkServiceDiscovery::TxtRecords& txt, std::vector<unsigned char>& out) {
    out.clear();
    for (const auto& [key, value] : txt) {
        const std::string entry = key + "=" + value;
        if (entry.size() > 255 || out.size() + 1 + entry.size() > kMaxTxtRecordBytes)
            return false;
        out.push_back(static_cast<unsigned char>(entry.size()));
        out.insert(out.end(), entry.begin(), entry.end());
    }
    return true;
}

std::unique_ptr<NetworkServiceDiscovery::Backend> make_backend(Api api, std::shared_ptr<void> keep_alive) {
    return std::make_unique<BonjourBackend>(std::move(api), std::move(keep_alive));
}

} // namespace vellum::events::detail::dnssd

#if defined(_WIN32)

#include <vellum/runtime/dynamic_library.hpp>

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <winsock2.h>
#include <ws2tcpip.h>

namespace vellum::events {

namespace {

using detail::dnssd::DNSServiceRef;
using SockFd = SOCKET(VELLUM_DNSSD_API*)(DNSServiceRef);

int wait_on_socket(SockFd sock_fd, DNSServiceRef ref, int timeout_ms) {
    const SOCKET fd = sock_fd(ref);
    if (fd == INVALID_SOCKET)
        return -1;
    fd_set fds;
    FD_ZERO(&fds);
    FD_SET(fd, &fds);
    timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    const int n = ::select(0, &fds, nullptr, nullptr, &tv);
    if (n == SOCKET_ERROR)
        return -1;
    return n > 0 && FD_ISSET(fd, &fds) ? 1 : 0;
}

std::string address_of(const std::string& host) {
    addrinfo hints{};
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* res = nullptr;
    std::string out;
    if (::getaddrinfo(host.c_str(), nullptr, &hints, &res) != 0 || res == nullptr)
        return out;
    char buf[INET6_ADDRSTRLEN] = {0};
    void* addr = nullptr;
    if (res->ai_family == AF_INET)
        addr = &reinterpret_cast<sockaddr_in*>(res->ai_addr)->sin_addr;
    else if (res->ai_family == AF_INET6)
        addr = &reinterpret_cast<sockaddr_in6*>(res->ai_addr)->sin6_addr;
    if (addr && ::inet_ntop(res->ai_family, addr, buf, sizeof(buf)) != nullptr)
        out = buf;
    ::freeaddrinfo(res);
    return out;
}

bool load_api(vellum::runtime::DynamicLibrary& lib, detail::dnssd::Api& api, SockFd& sock_fd) {
    auto get = [&](auto& slot, const char* name) {
        slot = reinterpret_cast<std::remove_reference_t<decltype(slot)>>(lib.find_symbol(name));
        return slot != nullptr;
    };
    bool ok = true;
    ok &= get(api.DNSServiceBrowse, "DNSServiceBrowse");
    ok &= get(api.DNSServiceResolve, "DNSServiceResolve");
    ok &= get(api.DNSServiceRegister, "DNSServiceRegister");
    ok &= get(api.DNSServiceProcessResult, "DNSServiceProcessResult");
    ok &= get(api.DNSServiceRefDeallocate, "DNSServiceRefDeallocate");
    ok &= get(sock_fd, "DNSServiceRefSockFD");
    return ok;
}

} // namespace

// Returns nullptr when dnssd.dll is not present (no Bonjour SDK installed).
// install_default_backend then reports "no mDNS available" to the caller, the
// same contract as Linux when avahi-daemon is not running.
std::unique_ptr<NetworkServiceDiscovery::Backend> make_windows_bonjour_backend() {
    auto lib = std::make_shared<vellum::runtime::DynamicLibrary>();
    if (!lib->open("dnssd.dll"))
        return nullptr;
    detail::dnssd::Api api;
    SockFd sock_fd = nullptr;
    if (!load_api(*lib, api, sock_fd))
        return nullptr;
    api.wait_readable = [sock_fd](DNSServiceRef ref, int timeout_ms) {
        return wait_on_socket(sock_fd, ref, timeout_ms);
    };
    api.address_of = &address_of;
    return detail::dnssd::make_backend(std::move(api), std::move(lib));
}

} // namespace vellum::events

#endif // _WIN32
