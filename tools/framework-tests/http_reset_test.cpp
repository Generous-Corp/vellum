// Dropped connections in the runtime's HTTP clients. Every connection goes to
// this machine.
#include "catch_shim.hpp"
#include "http_transport.hpp"

#include <mbedtls/ctr_drbg.h>
#include <mbedtls/ecp.h>
#include <mbedtls/entropy.h>
#include <mbedtls/pk.h>
#include <mbedtls/x509_crt.h>

#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <spawn.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <memory>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#if defined(__APPLE__)
#include <mach-o/dyld.h>
#endif

extern char** environ;

using namespace std::chrono_literals;
using namespace vellum::runtime;
namespace fs = std::filesystem;

namespace {

using Clock = std::chrono::steady_clock;

struct SelfSignedCertificate {
    std::string cert_pem;
    std::string key_pem;
};

// A P-256 key and a self-signed certificate for localhost, valid now.
SelfSignedCertificate make_self_signed_certificate() {
    SelfSignedCertificate out;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context drbg;
    mbedtls_pk_context key;
    mbedtls_x509write_cert crt;
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&drbg);
    mbedtls_pk_init(&key);
    mbedtls_x509write_crt_init(&crt);

    const char* personalization = "vellum-test-http-tls";
    REQUIRE(mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy,
                                  reinterpret_cast<const unsigned char*>(personalization),
                                  std::strlen(personalization)) == 0);
    REQUIRE(mbedtls_pk_setup(&key, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)) == 0);
    REQUIRE(mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(key),
                                mbedtls_ctr_drbg_random, &drbg) == 0);

    mbedtls_x509write_crt_set_version(&crt, MBEDTLS_X509_CRT_VERSION_3);
    mbedtls_x509write_crt_set_md_alg(&crt, MBEDTLS_MD_SHA256);
    mbedtls_x509write_crt_set_subject_key(&crt, &key);
    mbedtls_x509write_crt_set_issuer_key(&crt, &key);
    const std::string name = "CN=localhost";
    REQUIRE(mbedtls_x509write_crt_set_subject_name(&crt, name.c_str()) == 0);
    REQUIRE(mbedtls_x509write_crt_set_issuer_name(&crt, name.c_str()) == 0);
    unsigned char serial[] = {0x01};
    REQUIRE(mbedtls_x509write_crt_set_serial_raw(&crt, serial, sizeof(serial)) == 0);
    REQUIRE(mbedtls_x509write_crt_set_validity(&crt, "20240101000000", "20991231235959") == 0);
    REQUIRE(mbedtls_x509write_crt_set_basic_constraints(&crt, 0, -1) == 0);

    std::vector<unsigned char> buffer(8192, 0);
    REQUIRE(mbedtls_x509write_crt_pem(&crt, buffer.data(), buffer.size(), mbedtls_ctr_drbg_random,
                                      &drbg) == 0);
    out.cert_pem = reinterpret_cast<const char*>(buffer.data());
    std::fill(buffer.begin(), buffer.end(), 0);
    REQUIRE(mbedtls_pk_write_key_pem(&key, buffer.data(), buffer.size()) == 0);
    out.key_pem = reinterpret_cast<const char*>(buffer.data());

    mbedtls_x509write_crt_free(&crt);
    mbedtls_pk_free(&key);
    mbedtls_ctr_drbg_free(&drbg);
    mbedtls_entropy_free(&entropy);
    return out;
}

class Socket {
  public:
    explicit Socket(int fd = -1) : fd_(fd) {}
    Socket(Socket&& other) noexcept : fd_(std::exchange(other.fd_, -1)) {}
    Socket& operator=(Socket&&) = delete;
    ~Socket() {
        if (fd_ >= 0)
            ::close(fd_);
    }
    int get() const {
        return fd_;
    }
    // Closes with a reset instead of an orderly end.
    void reset() {
        const linger now{1, 0};
        ::setsockopt(fd_, SOL_SOCKET, SO_LINGER, &now, sizeof now);
        ::close(std::exchange(fd_, -1));
    }

  private:
    int fd_;
};

sockaddr_in local_address(int port) {
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_port = htons(static_cast<std::uint16_t>(port));
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    return address;
}

class Listener {
  public:
    explicit Listener(int backlog = 64) : socket_(::socket(AF_INET, SOCK_STREAM, 0)) {
        auto address = local_address(0);
        socklen_t size = sizeof address;
        REQUIRE(::bind(socket_.get(), reinterpret_cast<sockaddr*>(&address), size) == 0);
        REQUIRE(::listen(socket_.get(), backlog) == 0);
        REQUIRE(::getsockname(socket_.get(), reinterpret_cast<sockaddr*>(&address), &size) == 0);
        port_ = ntohs(address.sin_port);
    }
    int port() const {
        return port_;
    }
    bool has_connection(std::chrono::milliseconds wait) const {
        pollfd waiting{socket_.get(), POLLIN, 0};
        return ::poll(&waiting, 1, static_cast<int>(wait.count())) > 0;
    }

  protected:
    Socket socket_;

  private:
    int port_ = 0;
};

// Passes bytes between a client and a local server, and resets the client's
// connection once it has passed the given number of bytes in one direction.
class ResetRelay : public Listener {
  public:
    static constexpr std::size_t never = static_cast<std::size_t>(-1);

    ResetRelay(int server_port, std::size_t from_client, std::size_t from_server)
        : server_port_(server_port), from_client_(from_client), from_server_(from_server),
          thread_([this] { run(); }) {}
    ~ResetRelay() {
        stop_ = true;
        thread_.join();
    }
    int resets() const {
        return resets_;
    }

  private:
    void run() {
        while (!stop_)
            if (has_connection(20ms))
                serve(Socket(::accept(socket_.get(), nullptr, nullptr)));
    }
    void reset(Socket& client) {
        client.reset();
        ++resets_;
    }
    void serve(Socket client) {
        if (from_client_ == 0)
            return reset(client);
        Socket server(::socket(AF_INET, SOCK_STREAM, 0));
        const auto address = local_address(server_port_);
        if (::connect(server.get(), reinterpret_cast<const sockaddr*>(&address), sizeof address))
            return;
        std::size_t up = 0, down = 0;
        std::array<char, 4096> buffer;
        while (!stop_) {
            std::array<pollfd, 2> ready{{{client.get(), POLLIN, 0}, {server.get(), POLLIN, 0}}};
            if (::poll(ready.data(), ready.size(), 20) <= 0)
                continue;
            for (int side = 0; side < 2; ++side) {
                if (!ready[side].revents)
                    continue;
                const auto size = ::recv(ready[side].fd, buffer.data(), buffer.size(), 0);
                if (size <= 0)
                    return;
                for (ssize_t sent = 0; sent < size;) {
                    const auto part = ::send(ready[1 - side].fd, buffer.data() + sent,
                                             static_cast<std::size_t>(size - sent), 0);
                    if (part <= 0)
                        return;
                    sent += part;
                }
                (side == 0 ? up : down) += static_cast<std::size_t>(size);
                if (up >= from_client_ || down >= from_server_) {
                    // The kernel may ignore a reset that overtakes data still
                    // on its way, so let the client read what was sent.
                    std::this_thread::sleep_for(50ms);
                    return reset(client);
                }
            }
        }
    }

    const int server_port_;
    const std::size_t from_client_, from_server_;
    std::atomic<bool> stop_{false};
    std::atomic<int> resets_{0};
    std::thread thread_;
};

const SelfSignedCertificate& certificate() {
    static const auto made = make_self_signed_certificate();
    return made;
}

constexpr std::size_t kBodySize = 4 * 1024 * 1024;

// The same routes over plain HTTP or TLS.
class Server {
  public:
    explicit Server(bool tls) : tls_(tls) {
        if (tls)
            server_ = std::make_unique<httplib::SSLServer>(httplib::SSLServer::PemMemory{
                certificate().cert_pem.c_str(), certificate().cert_pem.size(),
                certificate().key_pem.c_str(), certificate().key_pem.size(), nullptr, 0, nullptr});
        else
            server_ = std::make_unique<httplib::Server>();
        server_->Get("/body", [](const httplib::Request&, httplib::Response& response) {
            response.set_content(std::string(kBodySize, 'd'), "application/octet-stream");
        });
        server_->Post("/upload", [](const httplib::Request& request, httplib::Response& response) {
            response.set_content(std::to_string(request.body.size()), "text/plain");
        });
        port_ = server_->bind_to_any_port("127.0.0.1");
        thread_ = std::thread([this] { server_->listen_after_bind(); });
        server_->wait_until_ready();
    }
    ~Server() {
        server_->stop();
        thread_.join();
    }
    int port() const {
        return port_;
    }
    std::string url(const std::string& path, int port = 0) const {
        return (tls_ ? "https://localhost:" : "http://localhost:") +
               std::to_string(port ? port : port_) + path;
    }

  private:
    const bool tls_;
    std::unique_ptr<httplib::Server> server_;
    int port_ = 0;
    std::thread thread_;
};

class TemporaryFolder {
  public:
    TemporaryFolder() {
        std::string name = (fs::temp_directory_path() / "vellum-http-reset-XXXXXX").string();
        REQUIRE(::mkdtemp(name.data()) != nullptr);
        path = name;
        std::ofstream(path / "ca.pem") << certificate().cert_pem;
    }
    ~TemporaryFolder() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
    fs::path path;
};

std::string own_path() {
#if defined(__APPLE__)
    std::uint32_t size = 0;
    _NSGetExecutablePath(nullptr, &size);
    std::string path(size, '\0');
    REQUIRE(_NSGetExecutablePath(path.data(), &size) == 0);
    return path.c_str();
#else
    return fs::read_symlink("/proc/self/exe").string();
#endif
}

// Runs one request in a new process in which SIGPIPE has its default action,
// as it has in most hosts. The local servers here ignore it for this process.
// Returns the wait status.
int run_child(const std::string& mode, const std::string& url, const std::string& folder,
              const std::string& expected) {
    std::vector<std::string> settings{"VELLUM_HTTP_CHILD_MODE=" + mode, "VELLUM_HTTP_CHILD_URL=" + url,
                                      "VELLUM_HTTP_CHILD_FOLDER=" + folder,
                                      "VELLUM_HTTP_CHILD_EXPECTED=" + expected};
    std::vector<char*> environment;
    for (auto& setting : settings)
        environment.push_back(setting.data());
    for (char** entry = environ; *entry; ++entry)
        environment.push_back(*entry);
    environment.push_back(nullptr);

    posix_spawnattr_t attributes;
    REQUIRE(posix_spawnattr_init(&attributes) == 0);
    sigset_t defaults;
    sigemptyset(&defaults);
    sigaddset(&defaults, SIGPIPE);
    REQUIRE(posix_spawnattr_setsigdefault(&attributes, &defaults) == 0);
    REQUIRE(posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSIGDEF) == 0);
    auto path = own_path();
    std::array<char*, 2> arguments{path.data(), nullptr};
    pid_t child = 0;
    const int spawned = posix_spawn(&child, path.c_str(), nullptr, &attributes, arguments.data(),
                                    environment.data());
    posix_spawnattr_destroy(&attributes);
    REQUIRE(spawned == 0);

    int status = 0;
    for (const auto limit = Clock::now() + 30s; ::waitpid(child, &status, WNOHANG) == 0;) {
        if (Clock::now() > limit) {
            ::kill(child, SIGKILL);
            ::waitpid(child, &status, 0);
            const bool child_ended = false;
            REQUIRE(child_ended);
        }
        std::this_thread::sleep_for(5ms);
    }
    return status;
}

HttpRequest get(const std::string& url) {
    HttpRequest request;
    request.url = url;
    request.timeout_seconds = 10;
    return request;
}

} // namespace

// The child's half of `run_child`: one request, with the expected outcome.
static void child_request() {
    const auto setting = [](const char* name) {
        const char* value = std::getenv(name);
        REQUIRE(value != nullptr);
        return std::string(value);
    };
    const auto mode = setting("VELLUM_HTTP_CHILD_MODE");
    const auto url = setting("VELLUM_HTTP_CHILD_URL");
    const fs::path folder = setting("VELLUM_HTTP_CHILD_FOLDER");
    const bool succeeds = setting("VELLUM_HTTP_CHILD_EXPECTED") == "success";

    struct sigaction current{};
    REQUIRE(::sigaction(SIGPIPE, nullptr, &current) == 0);
    REQUIRE(current.sa_handler == SIG_DFL);

    if (mode == "download") {
        const DownloadRequest request{.url = url,
                                      .dest = folder / "download.bin",
                                      .resume = false,
                                      .timeout_seconds = 10,
                                      .allow_unverified = true};
        const auto result = detail::download_file_trusting(request, (folder / "ca.pem").string());
        std::printf("  download: \"%s\"\n", result.error.c_str());
        REQUIRE(result.ok == succeeds);
        REQUIRE(result.error.starts_with("http error") != succeeds);
    } else {
        auto request = get(url);
        if (mode == "upload") {
            request.method = "POST";
            request.body.assign(kBodySize, 'u');
        }
        std::ifstream ca(folder / "ca.pem");
        const std::string pem{std::istreambuf_iterator<char>(ca), {}};
        const auto response = detail::http_request_trusting(request, pem);
        std::printf("  %s: status %d, \"%s\"\n", mode.c_str(), response.status_code,
                    response.error.c_str());
        REQUIRE(response.ok() == succeeds);
        REQUIRE(response.error.empty() == succeeds);
    }
}

struct Moment {
    const char* name;
    const char* mode;
    const char* path;
    std::size_t from_client, from_server;
};

static void check_moment(const Moment& moment, bool tls) {
    std::printf(" %s, %s\n", tls ? "TLS" : "plain HTTP", moment.name);
    std::fflush(stdout);
    const TemporaryFolder folder;
    const Server server(tls);
    const ResetRelay relay(server.port(), moment.from_client, moment.from_server);
    const bool resets =
        moment.from_client != ResetRelay::never || moment.from_server != ResetRelay::never;
    // Without TLS the first write often gets out just before the reset arrives,
    // so one attempt would rarely meet the case.
    const int attempts = !tls && moment.from_client == 0 ? 30 : 1;
    for (int attempt = 0; attempt < attempts; ++attempt) {
        const int status = run_child(moment.mode, server.url(moment.path, relay.port()),
                                     folder.path.string(), resets ? "error" : "success");
        const int ended_by_signal = WIFSIGNALED(status) ? WTERMSIG(status) : 0;
        REQUIRE(ended_by_signal == 0);
        REQUIRE(WEXITSTATUS(status) == 0);
    }
    REQUIRE(relay.resets() == (resets ? attempts : 0));
}

TEST_CASE("A dropped connection is an error and does not end the process") {
    constexpr auto never = ResetRelay::never;
    constexpr Moment moments[] = {
        {"no reset, request", "request", "/body", never, never},
        {"no reset, upload", "upload", "/upload", never, never},
        {"no reset, download", "download", "/body", never, never},
        {"before the first write, request", "request", "/body", 0, never},
        {"before the first write, download", "download", "/body", 0, never},
        {"during the upload", "upload", "/upload", 256 * 1024, never},
        {"during the response, request", "request", "/body", never, 256 * 1024},
        {"during the response, download", "download", "/body", never, 256 * 1024},
    };
    for (const bool tls : {false, true})
        for (const auto& moment : moments) {
            try {
                check_moment(moment, tls);
            } catch (const catch_shim::RequireFailed&) {
                // Recorded. The remaining moments still run.
            }
        }
}

#if defined(SO_NOSIGPIPE)
TEST_CASE("A socket that cannot be made safe is closed and refused") {
    // Not a socket, so the option cannot be set.
    std::array<int, 2> ends{};
    REQUIRE(::pipe(ends.data()) == 0);
    const Socket other(ends[1]);
    bool refused = false;
    try {
        detail::prepare_http_socket(ends[0]);
    } catch (const detail::HttpSocketRefused&) {
        refused = true;
    }
    REQUIRE(refused);
    REQUIRE(::fcntl(ends[0], F_GETFD) == -1);
}
#endif

int main() {
    if (!std::getenv("VELLUM_HTTP_CHILD_MODE"))
        return framework_test::run_all();
    try {
        child_request();
    } catch (const catch_shim::RequireFailed&) {
        // Recorded and printed; the exit status reports it.
    }
    return framework_test::failures_in_case() == 0 ? 0 : 1;
}
