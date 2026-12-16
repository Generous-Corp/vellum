#pragma once
// The DNS-SD calls behind the Windows Bonjour backend, as a seam: dnssd.dll in
// production (bonjour_backend.cpp), a fake in tests. The types and constants
// mirror the documented public ABI of <dns_sd.h>, so the build does not need
// the Bonjour SDK header.

// NetworkServiceDiscovery, with its TxtRecords and Backend, is declared in
// volume_detector.hpp; service_discovery.hpp only adds the publisher helpers.
#include <vellum/events/volume_detector.hpp>

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

// Apple declares the DNS-SD entry points and callbacks DNSSD_API: __stdcall
// under MSVC, the default convention elsewhere.
#if defined(_MSC_VER)
#define VELLUM_DNSSD_API __stdcall
#else
#define VELLUM_DNSSD_API
#endif

namespace vellum::events::detail::dnssd {

using DNSServiceFlags = std::uint32_t;
using DNSServiceErrorType = std::int32_t;

struct _DNSServiceRef_t;
using DNSServiceRef = _DNSServiceRef_t*;

constexpr DNSServiceErrorType kDNSServiceErr_NoError = 0;
constexpr DNSServiceFlags kDNSServiceFlagsAdd = 0x2;
constexpr std::uint32_t kDNSServiceInterfaceIndexAny = 0;

// A TXT record's length travels as a uint16_t (RFC 6763 §6.1).
constexpr std::size_t kMaxTxtRecordBytes = 0xFFFF;

extern "C" {
using DNSServiceBrowseReply = void(VELLUM_DNSSD_API*)(
    DNSServiceRef, DNSServiceFlags, std::uint32_t /*interfaceIndex*/,
    DNSServiceErrorType, const char* /*serviceName*/,
    const char* /*regtype*/, const char* /*replyDomain*/,
    void* /*context*/);

using DNSServiceResolveReply = void(VELLUM_DNSSD_API*)(
    DNSServiceRef, DNSServiceFlags, std::uint32_t /*interfaceIndex*/,
    DNSServiceErrorType, const char* /*fullname*/,
    const char* /*hosttarget*/, std::uint16_t /*port (network order)*/,
    std::uint16_t /*txtLen*/, const unsigned char* /*txtRecord*/,
    void* /*context*/);

using DNSServiceRegisterReply = void(VELLUM_DNSSD_API*)(
    DNSServiceRef, DNSServiceFlags, DNSServiceErrorType,
    const char* /*name*/, const char* /*regtype*/, const char* /*domain*/,
    void* /*context*/);
} // extern "C"

struct Api {
    DNSServiceErrorType(VELLUM_DNSSD_API* DNSServiceBrowse)(
        DNSServiceRef*, DNSServiceFlags, std::uint32_t, const char*, const char*,
        DNSServiceBrowseReply, void*) = nullptr;
    DNSServiceErrorType(VELLUM_DNSSD_API* DNSServiceResolve)(
        DNSServiceRef*, DNSServiceFlags, std::uint32_t, const char*, const char*,
        const char*, DNSServiceResolveReply, void*) = nullptr;
    DNSServiceErrorType(VELLUM_DNSSD_API* DNSServiceRegister)(
        DNSServiceRef*, DNSServiceFlags, std::uint32_t, const char*, const char*,
        const char*, const char*, std::uint16_t, std::uint16_t,
        const void* /*txtRecord*/, DNSServiceRegisterReply, void*) = nullptr;
    DNSServiceErrorType(VELLUM_DNSSD_API* DNSServiceProcessResult)(DNSServiceRef) = nullptr;
    void(VELLUM_DNSSD_API* DNSServiceRefDeallocate)(DNSServiceRef) = nullptr;
    // Wait up to `timeout_ms` for a reply on `ref`: 1 when one is ready to
    // process, 0 on timeout, negative when the reference can no longer be
    // waited on.
    std::function<int(DNSServiceRef ref, int timeout_ms)> wait_readable;
    // The numeric address of a resolved host name, or empty.
    std::function<std::string(const std::string& host)> address_of;
};

// Encode `txt` as DNS-SD TXT record bytes. False when one entry exceeds 255
// bytes or the whole record exceeds kMaxTxtRecordBytes.
bool encode_txt_record(const NetworkServiceDiscovery::TxtRecords& txt,
                       std::vector<unsigned char>& out);

// The backend over `api`. `keep_alive` owns whatever provides it (the loaded
// DLL) and is released after the last reference is deallocated.
std::unique_ptr<NetworkServiceDiscovery::Backend> make_backend(Api api,
                                                               std::shared_ptr<void> keep_alive);

#if defined(_WIN32)
// dnssd.dll loaded from the system directory by its absolute path, owning the
// module (an HMODULE), or null when Bonjour is not installed. Never a search
// by name: a dnssd.dll beside the executable, in the working directory or on
// PATH is not loaded. The backend and its tests load it only through here.
// When `record` is given it receives the exact path and LoadLibraryEx flags
// used, so a test can check the search behavior without loading anything else.
struct TrustedLoadRecord {
    std::wstring path;
    unsigned long flags = 0;
};
std::shared_ptr<void> open_trusted_dnssd(TrustedLoadRecord* record = nullptr);
#endif

} // namespace vellum::events::detail::dnssd
