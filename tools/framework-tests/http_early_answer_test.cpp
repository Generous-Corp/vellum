// TLS answers that arrive before the client looks for them. Every connection
// goes to this machine.
#include "catch_shim.hpp"
#include "http_transport.hpp"
#include "self_signed_certificate.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <future>
#include <memory>
#include <string>
#include <utility>

using namespace std::chrono_literals;
using namespace vellum::runtime;

namespace {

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

namespace tls = httplib::tls;
using TlsContext = std::unique_ptr<void, decltype(&tls::free_context)>;
using TlsSession = std::unique_ptr<void, decltype(&tls::free_session)>;

TlsContext server_context() {
    TlsContext context(tls::create_server_context(), &tls::free_context);
    REQUIRE(context);
    REQUIRE(tls::set_server_cert_pem(context.get(), certificate().cert_pem.c_str(),
                                     certificate().key_pem.c_str(), nullptr));
    return context;
}

bool send_text(tls::session_t session, const std::string& text) {
    tls::TlsError error;
    return tls::write(session, text.data(), text.size(), error) ==
           static_cast<ssize_t>(text.size());
}

constexpr const char* kEarlyBody = "the whole answer";

// A local TLS server that answers one request.
class EarlyAnswer : public Listener {
  public:
    explicit EarlyAnswer(std::size_t body_before_answer)
        : context_(server_context()), body_before_answer_(body_before_answer) {
        const int size = 64 * 1024;
        REQUIRE(::setsockopt(socket_.get(), SOL_SOCKET, SO_RCVBUF, &size, sizeof size) == 0);
        served_ = std::async(std::launch::async, [this] { return serve(); });
    }
    bool served() {
        return served_.get();
    }

  private:
    bool serve() {
        if (!has_connection(10s))
            return false;
        const Socket client(::accept(socket_.get(), nullptr, nullptr));
        const timeval limit{10, 0};
        ::setsockopt(client.get(), SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
        detail::prepare_http_socket(client.get());
        const TlsSession session(tls::create_session(context_.get(), client.get()),
                                 &tls::free_session);
        if (!session || tls::accept(session.get()).code != tls::ErrorCode::Success)
            return false;

        std::string request;
        const auto read_more = [&] {
            std::array<char, 16 * 1024> buffer;
            tls::TlsError error;
            const auto size = tls::read(session.get(), buffer.data(), buffer.size(), error);
            if (size > 0)
                request.append(buffer.data(), static_cast<std::size_t>(size));
            return size > 0;
        };
        while (request.find("\r\n\r\n") == std::string::npos)
            if (!read_more())
                return false;
        if (request.find("100-continue") != std::string::npos &&
            !send_text(session.get(), "HTTP/1.1 100 Continue\r\n\r\n"))
            return false;
        const auto body = request.find("\r\n\r\n") + 4;
        while (request.size() < body + body_before_answer_)
            if (!read_more())
                return false;
        const std::string answer = kEarlyBody;
        if (!send_text(session.get(), "HTTP/1.1 200 Early\r\nContent-Length: " +
                                          std::to_string(answer.size()) + "\r\n\r\n" + answer))
            return false;
        while (read_more()) {
        }
        return true;
    }

    TlsContext context_;
    const std::size_t body_before_answer_;
    std::future<bool> served_;
};

} // namespace

static void check_kept(const std::string& text, std::size_t piece) {
    std::array<int, 2> ends{};
    REQUIRE(::socketpair(AF_UNIX, SOCK_STREAM, 0, ends.data()) == 0);
    const Socket near(ends[0]), far(ends[1]);
    const auto accepting = server_context();
    const TlsContext connecting(tls::create_client_context(), &tls::free_context);
    REQUIRE(connecting);
    REQUIRE(tls::load_ca_pem(connecting.get(), certificate().cert_pem.data(),
                             certificate().cert_pem.size()));
    const TlsSession server(tls::create_session(accepting.get(), far.get()), &tls::free_session);
    const TlsSession client(tls::create_session(connecting.get(), near.get()), &tls::free_session);
    REQUIRE(server);
    REQUIRE(client);
    REQUIRE(tls::set_sni(client.get(), "localhost"));
    auto accepted = std::async(std::launch::async, [&] { return tls::accept(server.get()).code; });
    REQUIRE(tls::connect(client.get()).code == tls::ErrorCode::Success);
    REQUIRE(accepted.get() == tls::ErrorCode::Success);

    REQUIRE_FALSE(tls::is_peer_closed(client.get(), near.get()));
    REQUIRE(send_text(server.get(), text));
    // The second check must not replace what the first one kept.
    REQUIRE_FALSE(tls::is_peer_closed(client.get(), near.get()));
    REQUIRE_FALSE(tls::is_peer_closed(client.get(), near.get()));
    REQUIRE(tls::pending(client.get()) == static_cast<int>(text.size()));

    std::string received;
    while (tls::pending(client.get()) > 0) {
        std::array<char, 64> buffer;
        tls::TlsError error;
        const auto size = tls::read(client.get(), buffer.data(), piece, error);
        REQUIRE(size > 0);
        received.append(buffer.data(), static_cast<std::size_t>(size));
    }
    REQUIRE(received == text);
}

TEST_CASE("Checking a TLS connection keeps the data that has arrived") {
    for (const char* text : {"H", "HTTP/1.1 200 OK"})
        for (const std::size_t piece : {1, 64})
            check_kept(text, piece);
}

TEST_CASE("A TLS answer that arrives before the client looks for it is read in full") {
    const std::string body = "field=value";
    EarlyAnswer server(body.size());
    httplib::SSLClient client("localhost", server.port());
    client.load_ca_cert_store(certificate().cert_pem.data(), certificate().cert_pem.size());
    client.set_read_timeout(10);
    int fd = -1;
    client.set_socket_options([&](int socket) { fd = socket; });

    // Fixes the order of events, so that the result does not depend on timing.
    bool arrived = false;
    const auto result = client.Post("/", body, "text/plain", [&](std::size_t, std::size_t) {
        pollfd waiting{fd, POLLIN, 0};
        arrived = ::poll(&waiting, 1, 10000) == 1;
        return true;
    });
    REQUIRE(arrived);
    if (!result)
        std::printf("  request: %s\n", httplib::to_string(result.error()).c_str());
    REQUIRE(result);
    REQUIRE(result->version == "HTTP/1.1");
    REQUIRE(result->status == 200);
    REQUIRE(result->reason == "Early");
    REQUIRE(result->body == kEarlyBody);
    client.stop();
    REQUIRE(server.served());
}

TEST_CASE("A TLS answer that arrives during the upload is read in full") {
    EarlyAnswer server(1);
    HttpRequest request;
    request.url = "https://localhost:" + std::to_string(server.port()) + "/upload";
    request.method = "POST";
    request.body = std::string(16 * 1024 * 1024, 'u');
    request.timeout_seconds = 10;
    const auto response = detail::http_request_trusting(request, certificate().cert_pem);
    std::printf("  upload: status %d, \"%s\"\n", response.status_code, response.error.c_str());
    REQUIRE(response.status_code == 200);
    REQUIRE(response.body == kEarlyBody);
    REQUIRE(server.served());
}

int main() {
    return framework_test::run_all();
}
