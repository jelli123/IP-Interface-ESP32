/*
 *  tls_import.cpp - A certificate from outside: check it before it is used.
 */

#include "tls_import.h"

#include <string.h>

#include <mbedtls/ecp.h>
#include <mbedtls/oid.h>
#include <mbedtls/pem.h>
#include <mbedtls/platform_util.h>
#include <mbedtls/rsa.h>

namespace
{
/** More than any public CA uses, and mbedTLS follows no more than eight. */
const size_t CHAIN_MAX = 6;

bool same(const mbedtls_x509_buf& a, const mbedtls_x509_buf& b)
{
    return a.len == b.len && memcmp(a.p, b.p, a.len) == 0;
}

/** Issued by itself: a root, or a certificate without any CA. */
bool selfIssued(const mbedtls_x509_crt& crt)
{
    return same(crt.subject_raw, crt.issuer_raw);
}

const char* checkKeyType(const mbedtls_pk_context& pk)
{
    switch (mbedtls_pk_get_type(&pk))
    {
        case MBEDTLS_PK_RSA:
        {
            size_t bits = mbedtls_pk_get_bitlen(&pk);
            if (bits < 2048) return "RSA keys below 2048 bits are refused by browsers";
            if (bits > 4096) return "RSA keys above 4096 bits are not supported";
            return nullptr;
        }
        case MBEDTLS_PK_ECKEY:
        case MBEDTLS_PK_ECDSA:
            // The two curves every browser takes in a certificate.
            switch (mbedtls_ecp_keypair_get_group_id(mbedtls_pk_ec(pk)))
            {
                case MBEDTLS_ECP_DP_SECP256R1:
                case MBEDTLS_ECP_DP_SECP384R1: return nullptr;
                default:                       return "only the curves P-256 and P-384 are supported";
            }
        default:
            return "only RSA and EC keys are supported";
    }
}

bool appendPem(const mbedtls_x509_crt& crt, std::vector<uint8_t>& out)
{
    // Base64 with a line break every 64 characters, and the two marker lines.
    size_t at = out.size(), room = crt.raw.len * 3 / 2 + 128, written = 0;
    out.resize(at + room);
    if (mbedtls_pem_write_buffer("-----BEGIN CERTIFICATE-----\n", "-----END CERTIFICATE-----\n",
                                 crt.raw.p, crt.raw.len, out.data() + at, room, &written) != 0)
        return false;
    out.resize(at + written - 1); // less the NUL, another one may follow
    return true;
}

/** Everything that has to be released again, whatever happens. */
struct Parsed
{
    mbedtls_x509_crt   all;     ///< as uploaded
    mbedtls_x509_crt   ordered; ///< the server's own first
    mbedtls_x509_crt   top;     ///< the end of the chain, taken as trusted
    mbedtls_pk_context key;

    Parsed()
    {
        mbedtls_x509_crt_init(&all);
        mbedtls_x509_crt_init(&ordered);
        mbedtls_x509_crt_init(&top);
        mbedtls_pk_init(&key);
    }
    ~Parsed()
    {
        mbedtls_x509_crt_free(&all);
        mbedtls_x509_crt_free(&ordered);
        mbedtls_x509_crt_free(&top);
        mbedtls_pk_free(&key);
    }
};

/** Whether every certificate is signed by the next one, up to the last. */
const char* checkSignatures(Parsed& p, const mbedtls_x509_crt* const* chain, size_t count)
{
    for (size_t i = 0; i + 1 < count; i++)
        if (mbedtls_x509_crt_parse_der(&p.ordered, chain[i]->raw.p, chain[i]->raw.len) != 0)
            return "out of memory";
    if (mbedtls_x509_crt_parse_der(&p.top, chain[count - 1]->raw.p, chain[count - 1]->raw.len) != 0)
        return "out of memory";

    uint32_t flags = 0;
    int      rc    = mbedtls_x509_crt_verify(&p.ordered, &p.top, nullptr, nullptr, &flags, nullptr, nullptr);

    if (rc != 0 && rc != MBEDTLS_ERR_X509_CERT_VERIFY_FAILED) return "the certificate chain could not be checked";
    if (flags & MBEDTLS_X509_BADCERT_NOT_TRUSTED)
        return "the certificates do not sign each other, is an intermediate certificate from another chain?";
    if (flags & (MBEDTLS_X509_BADCERT_BAD_MD | MBEDTLS_X509_BADCERT_BAD_PK | MBEDTLS_X509_BADCERT_BAD_KEY))
        return "the chain uses a key or signature that browsers no longer accept";
    return nullptr; // the validity is left to the caller
}
} // namespace

const char* tlsImport(const char* text, size_t length, TlsRandom random, TlsImport& out)
{
    out = TlsImport();

    if (length == 0 || strnlen(text, length) != length - 1)
        return "not a PEM file (PKCS#12 and DER have to be converted first)";
    if (strstr(text, "-----BEGIN CERTIFICATE-----") == nullptr)
        return "no certificate found, a PEM file is expected";
    if (strstr(text, "PRIVATE KEY-----") == nullptr)
        return "no private key found, it has to be uploaded together with the certificate";

    Parsed p;

    // Skips whatever else is in there, the key included.
    if (mbedtls_x509_crt_parse(&p.all, (const unsigned char*)text, length) != 0)
        return "a certificate could not be read";

    int rc = mbedtls_pk_parse_key(&p.key, (const unsigned char*)text, length, nullptr, 0, random, nullptr);
    if (rc == MBEDTLS_ERR_PK_PASSWORD_REQUIRED || rc == MBEDTLS_ERR_PK_PASSWORD_MISMATCH)
        return "the private key is protected by a password, that has to be removed first";
    if (rc != 0) return "the private key could not be read";

    // The server's certificate is the one with this key.
    const mbedtls_x509_crt* leaf = nullptr;
    for (const mbedtls_x509_crt* c = &p.all; c != nullptr && leaf == nullptr; c = c->next)
        if (mbedtls_pk_check_pair(&c->pk, &p.key, random, nullptr) == 0) leaf = c;
    if (leaf == nullptr) return "the private key belongs to none of the certificates";

    const char* problem = checkKeyType(leaf->pk);
    if (problem != nullptr) return problem;

    // Without these the server would find no certificate to use.
    if (mbedtls_x509_crt_check_key_usage(leaf, MBEDTLS_X509_KU_DIGITAL_SIGNATURE) != 0 ||
        mbedtls_x509_crt_check_extended_key_usage(leaf, MBEDTLS_OID_SERVER_AUTH,
                                                  MBEDTLS_OID_SIZE(MBEDTLS_OID_SERVER_AUTH)) != 0)
        return "the certificate is not meant for a server";

    // From there upwards, by name.
    const mbedtls_x509_crt* chain[CHAIN_MAX];
    size_t                  count = 0;
    for (const mbedtls_x509_crt* c = leaf; c != nullptr;)
    {
        if (count == CHAIN_MAX) return "the certificate chain is too long";
        chain[count++] = c;
        if (selfIssued(*c)) break;

        const mbedtls_x509_crt* issuer = &p.all;
        while (issuer != nullptr && !same(issuer->subject_raw, c->issuer_raw)) issuer = issuer->next;
        c = issuer;
    }

    for (const mbedtls_x509_crt* c = &p.all; c != nullptr; c = c->next)
    {
        bool used = false;
        for (size_t i = 0; i < count; i++) used = used || same(c->raw, chain[i]->raw);
        if (!used) return "there is a certificate that does not belong to the chain";
    }

    if (count > 1)
    {
        problem = checkSignatures(p, chain, count);
        if (problem != nullptr) return problem;
        if (selfIssued(*chain[count - 1])) count--;
    }

    for (size_t i = 0; i < count; i++)
        if (!appendPem(*chain[i], out.chain)) return "out of memory";
    out.chain.push_back(0);
    out.certificates = count;

    // An RSA key of 4096 bits takes 2.4 KiB.
    std::vector<uint8_t> buffer(3072);
    rc = mbedtls_pk_write_key_der(&p.key, buffer.data(), buffer.size());
    if (rc > 0) out.key.assign(buffer.end() - rc, buffer.end());
    mbedtls_platform_zeroize(buffer.data(), buffer.size());
    return rc > 0 ? nullptr : "the private key could not be converted";
}
