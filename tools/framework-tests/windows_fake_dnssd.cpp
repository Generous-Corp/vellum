// A stand-in for Apple's Bonjour `dnssd.dll`, built beside the Windows
// discovery test. It exports the six entry points the Windows backend resolves
// and does nothing else, so the test can prove the backend installs when the
// library is present without a Bonjour SDK on the machine.

#include <cstdint>

#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#define FAKE_DNSSD_EXPORT extern "C" __declspec(dllexport)

FAKE_DNSSD_EXPORT std::int32_t __stdcall DNSServiceBrowse() { return 0; }
FAKE_DNSSD_EXPORT std::int32_t __stdcall DNSServiceResolve() { return 0; }
FAKE_DNSSD_EXPORT std::int32_t __stdcall DNSServiceRegister() { return 0; }
FAKE_DNSSD_EXPORT std::int32_t __stdcall DNSServiceProcessResult() { return 0; }
FAKE_DNSSD_EXPORT void __stdcall DNSServiceRefDeallocate() {}
FAKE_DNSSD_EXPORT std::uintptr_t __stdcall DNSServiceRefSockFD() { return ~std::uintptr_t{0}; }
