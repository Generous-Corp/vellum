#pragma once

// Shared by the runtime's HTTP clients. Not installed.

#include <vellum/runtime/http.hpp>
#include <vellum/runtime/model_download.hpp>

#include <httplib.h>

#include <stdexcept>
#include <string>

namespace vellum::runtime::detail {

/// Thrown out of httplib's socket callback to end a request before it connects.
struct HttpSocketRefused : std::runtime_error {
    using std::runtime_error::runtime_error;
};

/// Socket callback of every client. httplib calls it on each new socket before
/// connecting. Afterwards a write to a connection the peer has reset fails with
/// an error on Apple systems. By default it raises SIGPIPE, which ends the whole
/// process. The process's signal handling does not change. Linux has no such
/// socket option, so nothing changes there.
inline void prepare_http_socket(socket_t socket) {
#ifdef SO_NOSIGPIPE
    if (!httplib::set_socket_opt(socket, SOL_SOCKET, SO_NOSIGPIPE, 1)) {
        // httplib does not close a socket whose callback throws.
        httplib::detail::close_socket(socket);
        throw HttpSocketRefused("could not prepare the socket");
    }
#else
    (void)socket;
#endif
}

/// `http_request` and `download_file` with the trusted certificates replaced,
/// for tests that need a complete TLS exchange with a local server.
HttpResponse http_request_trusting(const HttpRequest& request, const std::string& ca_pem);
DownloadResult download_file_trusting(const DownloadRequest& request, const std::string& ca_file);

} // namespace vellum::runtime::detail
