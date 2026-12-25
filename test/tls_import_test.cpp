/*
 *  tls_import_test.cpp - src/tls_import.cpp with chains made on the spot: what
 *  the usual tools hand out has to be taken, what a browser or the server
 *  itself would refuse has to be named.
 */

#include <stdio.h>
#include <string.h>

#include <map>
#include <string>

#include <mbedtls/ctr_drbg.h>
#include <mbedtls/entropy.h>
#include <mbedtls/oid.h>
#include <mbedtls/pem.h>
#include <mbedtls/rsa.h>

#include "tls_import.h"

static int failures = 0;
#define CHECK(what) check((what), #what, __LINE__)
static void check(bool ok, const char* what, int line)
{
    if (ok) return;
    failures++;
    printf("  FAILED line %d: %s\n", line, what);
}

static mbedtls_entropy_context  entropy;
static mbedtls_ctr_drbg_context drbg;
static int rnd(void*, unsigned char* out, size_t length) { return mbedtls_ctr_drbg_random(&drbg, out, length); }

/** A key, and the certificate it was last issued. */
struct Entity
{
    std::string        name;
    mbedtls_pk_context key;

    Entity(const char* n, int rsaBits = 0, mbedtls_ecp_group_id curve = MBEDTLS_ECP_DP_SECP256R1) : name(n)
    {
        mbedtls_pk_init(&key);
        mbedtls_pk_setup(&key, mbedtls_pk_info_from_type(rsaBits ? MBEDTLS_PK_RSA : MBEDTLS_PK_ECKEY));
        CHECK((rsaBits ? mbedtls_rsa_gen_key(mbedtls_pk_rsa(key), rnd, nullptr, rsaBits, 65537)
                       : mbedtls_ecp_gen_key(curve, mbedtls_pk_ec(key), rnd, nullptr)) == 0);
    }
    ~Entity() { mbedtls_pk_free(&key); }

    std::string keyPem() const
    {
        unsigned char text[8000];
        CHECK(mbedtls_pk_write_key_pem(&key, text, sizeof(text)) == 0);
        return (char*)text;
    }
};

enum { CA = 1, CLIENT_ONLY = 2, SIGN_ONLY_CERTS = 4 };

static std::string issue(const Entity& subject, const Entity& issuer, int options = 0,
                         mbedtls_md_type_t md = MBEDTLS_MD_SHA256)
{
    mbedtls_x509write_cert crt;
    mbedtls_x509write_crt_init(&crt);
    unsigned char serial[8], text[8000];
    rnd(nullptr, serial, sizeof(serial));
    serial[0] = 0x41;
    mbedtls_x509write_crt_set_version(&crt, MBEDTLS_X509_CRT_VERSION_3);
    mbedtls_x509write_crt_set_md_alg(&crt, md);
    mbedtls_x509write_crt_set_subject_key(&crt, (mbedtls_pk_context*)&subject.key);
    mbedtls_x509write_crt_set_issuer_key(&crt, (mbedtls_pk_context*)&issuer.key);
    int rc = mbedtls_x509write_crt_set_serial_raw(&crt, serial, sizeof(serial));
    rc |= mbedtls_x509write_crt_set_subject_name(&crt, ("CN=" + subject.name).c_str());
    rc |= mbedtls_x509write_crt_set_issuer_name(&crt, ("CN=" + issuer.name).c_str());
    rc |= mbedtls_x509write_crt_set_validity(&crt, "20200101000000", "20210101000000"); // not looked at
    rc |= mbedtls_x509write_crt_set_basic_constraints(&crt, options & CA, -1);
    if (options & (CA | SIGN_ONLY_CERTS))
        rc |= mbedtls_x509write_crt_set_key_usage(&crt, MBEDTLS_X509_KU_KEY_CERT_SIGN);
    if (options & CLIENT_ONLY)
    {
        mbedtls_asn1_sequence usage;
        memset(&usage, 0, sizeof(usage));
        usage.buf.tag = MBEDTLS_ASN1_OID;
        usage.buf.p   = (unsigned char*)MBEDTLS_OID_CLIENT_AUTH;
        usage.buf.len = MBEDTLS_OID_SIZE(MBEDTLS_OID_CLIENT_AUTH);
        rc |= mbedtls_x509write_crt_set_ext_key_usage(&crt, &usage);
    }
    rc |= mbedtls_x509write_crt_pem(&crt, text, sizeof(text), rnd, nullptr);
    CHECK(rc == 0);
    mbedtls_x509write_crt_free(&crt);
    return (char*)text;
}

static const char* import(const std::string& text, TlsImport& out)
{
    return tlsImport(text.c_str(), text.size() + 1, rnd, out);
}

/** Taken, with this chain, and good enough for a server context. */
static void taken(int line, const std::string& text, const std::string& chain, size_t certificates)
{
    TlsImport   out;
    const char* problem = import(text, out);
    if (problem != nullptr) printf("  line %d: %s\n", line, problem);
    check(problem == nullptr, "accepted", line);
    if (problem != nullptr) return;
    check(out.certificates == certificates, "number of certificates", line);
    check(out.chain.back() == 0 && chain == (const char*)out.chain.data(), "chain in order", line);
    int  rc      = 0;
    auto context = TlsContext::create(out.chain, out.key, rnd, rc);
    check(context && rc == 0, "context", line);
    size_t n = 0;
    for (const mbedtls_x509_crt* c = context ? &context->certificate() : nullptr; c; c = c->next) n++;
    check(n == certificates, "certificates in the context", line);
}
#define TAKEN(...) taken(__LINE__, __VA_ARGS__)

static void refused(int line, const std::string& text, const char* expected)
{
    TlsImport   out;
    const char* problem = import(text, out);
    if (problem != nullptr && strstr(problem, expected) != nullptr) return;
    printf("  line %d: got '%s'\n", line, problem ? problem : "accepted");
    check(false, expected, line);
}
#define REFUSED(...) refused(__LINE__, __VA_ARGS__)

int main()
{
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&drbg);
    CHECK(mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy, nullptr, 0) == 0);

    Entity root("Root", 2048), middle("Middle"), server("knx.example.org"), other("other.example.org");
    std::string rootPem   = issue(root, root, CA);
    std::string middlePem = issue(middle, root, CA);
    std::string leaf      = issue(server, middle);
    std::string key       = server.keyPem();
    std::string chain     = leaf + middlePem;

    printf("Chains as the usual tools leave them\n");
    TAKEN(chain + key, chain, 2);
    TAKEN(key + chain, chain, 2);
    TAKEN(middlePem + key + leaf, chain, 2);                 // wrong way round
    TAKEN(leaf + key + chain + rootPem, chain, 2);           // cert, key, fullchain and root together
    TAKEN("Bag Attributes\n  x\n" + leaf + "\nkey:\n" + key + middlePem, chain, 2);
    TAKEN(leaf + key, leaf, 1);                              // incomplete, but nothing to tell it by
    TAKEN("-----BEGIN EC PARAMETERS-----\nBggqhkjOPQMBBw==\n-----END EC PARAMETERS-----\n" + key + chain, chain, 2);
    {
        std::string dos;
        for (char c : chain + key) dos += (c == '\n') ? std::string("\r\n") : std::string(1, c);
        TAKEN(dos, chain, 2);
    }
    {
        Entity      own("sbip.lan"), big("rsa.example.org", 2048), p384("p384", 0, MBEDTLS_ECP_DP_SECP384R1);
        std::string a = issue(own, own), b = issue(big, middle), c = issue(p384, root, 0, MBEDTLS_MD_SHA384);
        TAKEN(a + own.keyPem(), a, 1); // signed by itself: the root is the certificate
        TAKEN(b + middlePem + big.keyPem(), b + middlePem, 2);
        TAKEN(c + rootPem + p384.keyPem(), c, 1);
    }

    printf("What has to be refused\n");
    REFUSED("", "no certificate");
    REFUSED("hello", "no certificate");
    REFUSED(chain, "no private key");
    REFUSED(key, "no certificate");
    REFUSED(chain + other.keyPem(), "belongs to none");
    REFUSED(chain + key + issue(other, middle), "does not belong to the chain");
    REFUSED(leaf + rootPem + key, "does not belong to the chain"); // the one between is missing
    REFUSED(issue(server, middle, CLIENT_ONLY) + middlePem + key, "not meant for a server");
    REFUSED(issue(server, middle, SIGN_ONLY_CERTS) + middlePem + key, "not meant for a server");
    REFUSED(leaf + key.substr(0, key.size() / 2), "private key");
    {
        std::string broken = middlePem;
        broken[200] = (broken[200] == 'A') ? 'B' : 'A';
        std::string result = leaf + broken + key;
        TlsImport   out;
        CHECK(import(result, out) != nullptr);

        // The right name, but another CA.
        Entity impostor("Middle");
        REFUSED(leaf + issue(impostor, root, CA) + key, "do not sign each other");
        // The right key, but no CA.
        REFUSED(leaf + issue(middle, root) + key, "do not sign each other");
    }
    {
        Entity weak("weak", 1024), odd("odd", 0, MBEDTLS_ECP_DP_SECP521R1), old("old");
        REFUSED(issue(weak, middle) + middlePem + weak.keyPem(), "below 2048");
        REFUSED(issue(odd, middle) + middlePem + odd.keyPem(), "P-256 and P-384");
        REFUSED(issue(old, middle, 0, MBEDTLS_MD_SHA1) + middlePem + old.keyPem(), "no longer accept");
    }
    REFUSED(leaf + "-----BEGIN ENCRYPTED PRIVATE KEY-----\n"
                   "MIHsMFcGCSqGSIb3DQEFDTBKMCkGCSqGSIb3DQEFDDAcBAgAAAAAAAAAAAICCAAw\n"
                   "DAYIKoZIhvcNAgkFADAdBglghkgBZQMEASoEEAAAAAAAAAAAAAAAAAAAAAAEgZAA\n"
                   "-----END ENCRYPTED PRIVATE KEY-----\n", "private key");
    {
        std::string binary = chain + key;
        binary[100]        = 0;
        REFUSED(binary, "not a PEM file");
        TlsImport out;
        CHECK(tlsImport(binary.c_str(), 0, rnd, out) != nullptr);
    }
    {
        // Seven of them, each signing the next.
        std::string text = key;
        Entity*     above = new Entity("0");
        text += issue(*above, *above, CA);
        for (int i = 1; i < 7; i++)
        {
            Entity* below = new Entity(std::to_string(i).c_str());
            text += issue(*below, *above, CA);
            delete above;
            above = below;
        }
        REFUSED(text + issue(server, *above), "too long");
        delete above;
    }
    // Anything at all must end in an answer.
    unsigned accepted = 0;
    for (int i = 0; i < 3000; i++)
    {
        std::string   text = chain + key;
        unsigned char r[9];
        rnd(nullptr, r, sizeof(r));
        for (int n = 0; n <= r[8] % 3; n++) text[(r[2 * n] << 8 | r[2 * n + 1]) % text.size()] = (char)r[6 + n % 2];
        TlsImport out;
        if (import(text, out) == nullptr) accepted++;
    }
    printf("  %u of 3000 damaged files were still whole\n", accepted);

    mbedtls_ctr_drbg_free(&drbg);
    mbedtls_entropy_free(&entropy);
    printf(failures ? "TLS import: %d checks FAILED\n" : "TLS import: all checks passed\n", failures);
    return failures ? 1 : 0;
}
