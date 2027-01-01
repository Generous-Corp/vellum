// A certificate for the local TLS servers of the HTTP tests.
#pragma once

#include "catch_shim.hpp"

#include <mbedtls/ctr_drbg.h>
#include <mbedtls/ecp.h>
#include <mbedtls/entropy.h>
#include <mbedtls/pk.h>
#include <mbedtls/x509_crt.h>

#include <algorithm>
#include <cstring>
#include <string>
#include <vector>

struct SelfSignedCertificate {
    std::string cert_pem;
    std::string key_pem;
};

// A P-256 key and a self-signed certificate for localhost, valid now.
inline SelfSignedCertificate make_self_signed_certificate() {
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

inline const SelfSignedCertificate& certificate() {
    static const auto made = make_self_signed_certificate();
    return made;
}
