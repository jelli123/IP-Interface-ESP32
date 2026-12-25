/*
 *  tls_engine_test.cpp - src/tls_engine.cpp against an mbedTLS client in the
 *  same process, over a connection that behaves like the one of lwIP: a small
 *  send buffer, acknowledgements that arrive late and in odd portions.
 */

#include <stdio.h>
#include <string.h>

#include <random>
#include <string>

#include <mbedtls/ctr_drbg.h>
#include <mbedtls/entropy.h>
#include <mbedtls/error.h>
#include <mbedtls/oid.h>

#include "tls_engine.h"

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

static const uint8_t ADDRESS[4] = {192, 168, 178, 50};

static std::shared_ptr<TlsContext> makeContext(std::vector<uint8_t>* der = nullptr)
{
    TlsSelfSigned what;
    what.commonName = "sbip.local";
    what.dns[0]     = "sbip.local";
    what.dns[1]     = "sbip";
    what.ipv4       = ADDRESS;
    what.notBefore  = "20260101000000";
    what.notAfter   = "20280331000000";

    std::vector<uint8_t> certificate, key;
    int rc = tlsCreateSelfSigned(what, rnd, certificate, key);
    CHECK(rc == 0);
    auto context = TlsContext::create(certificate, key, rnd, rc);
    CHECK(rc == 0 && context);
    if (der) *der = certificate;
    return context;
}

/** One connection: engine on one side, mbedTLS client on the other. */
struct Link
{
    size_t               socket  = 5760; ///< send buffer of the server
    size_t               inside  = 0;    ///< taken by it, not acknowledged
    std::vector<uint8_t> toClient, toServer;
    std::string          atServer, atClient;
    size_t               plainAcked = 0;
    bool                 closeInDeliver = false;
    TlsEngine            engine;
    mbedtls_ssl_config   conf;
    mbedtls_ssl_context  ssl;
    int                  clientError = 0;

    explicit Link(std::shared_ptr<TlsContext> context, const mbedtls_ssl_session* resume = nullptr,
                  const int* suites = nullptr)
        : engine(context, sink, deliver, this)
    {
        CHECK(engine.begin() == 0);
        mbedtls_ssl_config_init(&conf);
        mbedtls_ssl_init(&ssl);
        mbedtls_ssl_config_defaults(&conf, MBEDTLS_SSL_IS_CLIENT, MBEDTLS_SSL_TRANSPORT_STREAM,
                                    MBEDTLS_SSL_PRESET_DEFAULT);
        mbedtls_ssl_conf_rng(&conf, rnd, nullptr);
        mbedtls_ssl_conf_authmode(&conf, MBEDTLS_SSL_VERIFY_NONE);
        if (suites) mbedtls_ssl_conf_ciphersuites(&conf, suites);
        CHECK(mbedtls_ssl_setup(&ssl, &conf) == 0);
        mbedtls_ssl_set_hostname(&ssl, "sbip.local");
        if (resume) CHECK(mbedtls_ssl_set_session(&ssl, resume) == 0);
        mbedtls_ssl_set_bio(&ssl, this, clientSend, clientReceive, nullptr);
    }
    ~Link()
    {
        mbedtls_ssl_free(&ssl);
        mbedtls_ssl_config_free(&conf);
    }

    static size_t sink(void* self, const uint8_t* data, size_t length)
    {
        Link&  l = *(Link*)self;
        size_t n = std::min(length, l.socket - l.inside);
        l.toClient.insert(l.toClient.end(), data, data + n);
        l.inside += n;
        return n;
    }
    static void deliver(void* self, uint8_t* data, size_t length)
    {
        Link& l = *(Link*)self;
        l.atServer.append((char*)data, length);
        if (l.closeInDeliver) l.engine.closeNotify();
    }
    static int clientSend(void* self, const unsigned char* data, size_t length)
    {
        Link& l = *(Link*)self;
        l.toServer.insert(l.toServer.end(), data, data + length);
        return (int)length;
    }
    static int clientReceive(void* self, unsigned char* out, size_t length)
    {
        Link& l = *(Link*)self;
        if (l.toClient.empty()) return MBEDTLS_ERR_SSL_WANT_READ;
        size_t n = std::min(length, l.toClient.size());
        memcpy(out, l.toClient.data(), n);
        l.toClient.erase(l.toClient.begin(), l.toClient.begin() + n);
        return (int)n;
    }

    /** The client has read everything, so all of it is acknowledged. */
    size_t acknowledge(size_t portion = SIZE_MAX)
    {
        size_t n = std::min(portion, inside);
        inside -= n;
        size_t plain = engine.acknowledged(n);
        plainAcked += plain;
        return plain;
    }

    TlsEngine::Status toEngine(size_t portion = SIZE_MAX)
    {
        TlsEngine::Status status = TlsEngine::OPEN;
        while (!toServer.empty() && status == TlsEngine::OPEN)
        {
            size_t               n = std::min(portion, toServer.size());
            std::vector<uint8_t> piece(toServer.begin(), toServer.begin() + n);
            toServer.erase(toServer.begin(), toServer.begin() + n);
            status = engine.process(piece.data(), piece.size());
        }
        return status;
    }

    TlsEngine::Status handshake(size_t portion = SIZE_MAX)
    {
        TlsEngine::Status status = TlsEngine::OPEN;
        for (int i = 0; i < 50 && status == TlsEngine::OPEN; i++)
        {
            clientError = mbedtls_ssl_handshake(&ssl);
            status      = toEngine(portion);
            CHECK(acknowledge() == 0); // never counts as an answer
            if (clientError == 0 && engine.established()) break;
            if (clientError != 0 && clientError != MBEDTLS_ERR_SSL_WANT_READ) break;
        }
        return status;
    }

    void clientReads()
    {
        unsigned char buffer[4000];
        int           rc;
        while ((rc = mbedtls_ssl_read(&ssl, buffer, sizeof(buffer))) > 0) atClient.append((char*)buffer, rc);
        clientError = rc;
    }
};

static std::string pattern(size_t length)
{
    std::string s(length, 0);
    for (size_t i = 0; i < length; i++) s[i] = (char)(i * 31 + (i >> 9));
    return s;
}

static void certificate()
{
    printf("Self made certificate\n");
    std::vector<uint8_t> der;
    auto                 context = makeContext(&der);
    mbedtls_x509_crt     crt;
    mbedtls_x509_crt_init(&crt);
    CHECK(mbedtls_x509_crt_parse_der(&crt, der.data(), der.size()) == 0);
    CHECK(crt.version == 3);
    CHECK(crt.MBEDTLS_PRIVATE(ca_istrue) == 0);
    CHECK(crt.valid_from.year == 2026 && crt.valid_to.year == 2028 && crt.valid_to.mon == 3);
    CHECK(mbedtls_x509_crt_check_key_usage(&crt, MBEDTLS_X509_KU_DIGITAL_SIGNATURE) == 0);
    CHECK(mbedtls_x509_crt_check_extended_key_usage(&crt, MBEDTLS_OID_SERVER_AUTH,
                                                    MBEDTLS_OID_SIZE(MBEDTLS_OID_SERVER_AUTH)) == 0);
    // Imported as trusted it has to verify, by name and by address.
    for (const char* name : {"sbip.local", "sbip", "192.168.178.50"})
    {
        uint32_t flags = 0;
        mbedtls_x509_crt_verify(&crt, &crt, nullptr, name, &flags, nullptr, nullptr);
        CHECK((flags & ~(uint32_t)(MBEDTLS_X509_BADCERT_FUTURE | MBEDTLS_X509_BADCERT_EXPIRED)) == 0);
    }
    uint32_t flags = 0;
    mbedtls_x509_crt_verify(&crt, &crt, nullptr, "other.local", &flags, nullptr, nullptr);
    CHECK(flags & MBEDTLS_X509_BADCERT_CN_MISMATCH);

    // Not two alike.
    std::vector<uint8_t> second;
    makeContext(&second);
    CHECK(der != second);

    // A key that does not belong to the certificate is refused.
    std::vector<uint8_t> a, keyA, b, keyB;
    TlsSelfSigned        what;
    what.commonName = "x";
    what.notBefore  = "20260101000000";
    what.notAfter   = "20270101000000";
    CHECK(tlsCreateSelfSigned(what, rnd, a, keyA) == 0 && tlsCreateSelfSigned(what, rnd, b, keyB) == 0);
    int error = 0;
    CHECK(!TlsContext::create(a, keyB, rnd, error) && error != 0);
    CHECK(!TlsContext::create({}, {}, rnd, error) && error != 0);
    mbedtls_x509_crt_free(&crt);
}

static void transfer(size_t portion, size_t ackPortion)
{
    printf("Transfer, input in pieces of %zd, acknowledged in pieces of %zd\n", (ssize_t)portion, (ssize_t)ackPortion);
    Link l(makeContext());
    CHECK(l.engine.space() == 0);
    CHECK(l.engine.write((const uint8_t*)"early", 5) == 0);
    CHECK(l.handshake(portion) == TlsEngine::OPEN);
    CHECK(l.engine.established() && !l.engine.resumed());

    std::string up = pattern(100000);
    for (size_t at = 0; at < up.size();)
    {
        int rc = mbedtls_ssl_write(&l.ssl, (const unsigned char*)up.data() + at, up.size() - at);
        CHECK(rc > 0);
        if (rc <= 0) return;
        at += rc;
        CHECK(l.toEngine(portion) == TlsEngine::OPEN);
    }
    CHECK(l.atServer == up);

    // The way ESPAsyncWebServer does it: chunks of two segments.
    std::string down = pattern(300000);
    size_t      sent = 0, rounds = 0;
    while (l.plainAcked < down.size() && ++rounds < 2000000)
    {
        while (sent < down.size() && l.engine.space() >= std::min<size_t>(2872, down.size() - sent))
        {
            size_t n = l.engine.write((const uint8_t*)down.data() + sent, std::min<size_t>(2872, down.size() - sent));
            CHECK(n > 0);
            if (n == 0) return;
            sent += n;
        }
        l.clientReads();
        l.acknowledge(ackPortion);
        CHECK(l.plainAcked <= sent);
    }
    l.clientReads();
    CHECK(l.atClient == down);
    CHECK(l.plainAcked == down.size());
    CHECK(l.engine.space() == TlsEngine::WINDOW);

    l.engine.closeNotify();
    l.engine.closeNotify();
    l.clientReads();
    CHECK(l.clientError == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY);
    CHECK(l.engine.write((const uint8_t*)"late", 4) == 0);
}

static void window()
{
    printf("Room for two chunks, then for the headers in small writes\n");
    Link l(makeContext());
    l.handshake();
    std::string chunk(2872, 'x');
    CHECK(l.engine.write((const uint8_t*)chunk.data(), chunk.size()) == chunk.size());
    CHECK(l.engine.space() >= chunk.size());
    CHECK(l.engine.write((const uint8_t*)chunk.data(), chunk.size()) == chunk.size());
    CHECK(l.inside == l.socket);     // the end of the second one had to wait
    CHECK(l.acknowledge(2872) == 0); // a record is longer than its content
    CHECK(l.acknowledge(29) == 2872);
    CHECK(l.acknowledge() == 2872);
    l.clientReads();
    CHECK(l.atClient == chunk + chunk);

    // More small writes than records are kept: must stop, not overflow.
    size_t total = 0;
    for (int i = 0; i < 100; i++) total += l.engine.write((const uint8_t*)"y", 1);
    CHECK(total < 100 && l.engine.space() == 0);
    CHECK(l.acknowledge() == total);
    CHECK(l.engine.space() == TlsEngine::WINDOW);
}

static void resumption()
{
    printf("Session tickets\n");
    auto                context = makeContext();
    mbedtls_ssl_session session;
    mbedtls_ssl_session_init(&session);
    {
        Link l(context);
        l.handshake();
        CHECK(!l.engine.resumed());
        CHECK(mbedtls_ssl_get_session(&l.ssl, &session) == 0);
    }
    for (int i = 0; i < 3; i++)
    {
        Link l(context, &session);
        CHECK(l.handshake() == TlsEngine::OPEN);
        CHECK(l.engine.established() && l.engine.resumed());
        mbedtls_ssl_write(&l.ssl, (const unsigned char*)"GET", 3);
        l.toEngine();
        CHECK(l.atServer == "GET");
    }
    {
        // A new certificate: the old ticket is worthless, the connection is not.
        Link l(makeContext(), &session);
        CHECK(l.handshake() == TlsEngine::OPEN);
        CHECK(l.engine.established() && !l.engine.resumed());
    }
    mbedtls_ssl_session_free(&session);
}

static void replaced()
{
    printf("Certificate replaced while a connection is open\n");
    auto context = makeContext();
    Link l(context);
    l.handshake();
    context.reset();
    context = makeContext();
    CHECK(l.engine.write((const uint8_t*)"still here", 10) == 10);
    l.clientReads();
    CHECK(l.atClient == "still here");
}

static void refused()
{
    printf("What has to be refused\n");
    {
        Link        l(makeContext());
        const char* http = "GET / HTTP/1.1\r\nHost: sbip\r\n\r\n";
        CHECK(l.engine.process((const uint8_t*)http, strlen(http)) == TlsEngine::FAILED);
        CHECK(l.engine.failed() && !l.engine.established());
        CHECK(l.engine.process((const uint8_t*)http, strlen(http)) == TlsEngine::CLOSED);
        CHECK(l.engine.space() == 0);
    }
    {
        // No forward secrecy, no authenticated encryption.
        static const int OLD[] = {MBEDTLS_TLS_RSA_WITH_AES_128_CBC_SHA, MBEDTLS_TLS_ECDHE_ECDSA_WITH_AES_128_CBC_SHA, 0};
        Link             l(makeContext(), nullptr, OLD);
        CHECK(l.handshake() == TlsEngine::FAILED);
        CHECK(!l.toClient.empty()); // an alert, not silence
    }
    {
        // One flipped bit in the application data.
        Link l(makeContext());
        l.handshake();
        mbedtls_ssl_write(&l.ssl, (const unsigned char*)"POST /api/ota", 13);
        l.toServer.back() ^= 1;
        CHECK(l.toEngine() == TlsEngine::FAILED);
        CHECK(l.atServer.empty());
    }
    std::mt19937 noise(1);
    for (int i = 0; i < 2000; i++)
    {
        // Damaged at random during the handshake: any outcome but a crash.
        static auto context = makeContext();
        Link        l(context);
        mbedtls_ssl_handshake(&l.ssl);
        for (int n = 0; n < 3; n++) l.toServer[noise() % l.toServer.size()] = (uint8_t)noise();
        l.toEngine(1 + noise() % 200);
    }
}

static void closing()
{
    printf("Closed from inside the callback, and by the client\n");
    {
        Link l(makeContext());
        l.handshake();
        l.closeInDeliver = true;
        mbedtls_ssl_write(&l.ssl, (const unsigned char*)"one", 3);
        mbedtls_ssl_write(&l.ssl, (const unsigned char*)"two", 3);
        CHECK(l.toEngine() == TlsEngine::CLOSED);
        CHECK(l.atServer == "one");
    }
    {
        Link l(makeContext());
        l.handshake();
        mbedtls_ssl_close_notify(&l.ssl);
        CHECK(l.toEngine() == TlsEngine::CLOSED);
    }

    printf("Closed with the socket full\n");
    {
        // The web server closes right after its last piece.
        Link l(makeContext());
        l.handshake();
        std::string down = pattern(TlsEngine::WINDOW);
        l.socket         = 2000;
        for (size_t sent = 0; sent < down.size();)
        {
            size_t n = l.engine.write((const uint8_t*)down.data() + sent, std::min<size_t>(2872, down.size() - sent));
            CHECK(n > 0);
            if (n == 0) return;
            sent += n;
        }
        l.engine.closeNotify();

        size_t         length = 0;
        const uint8_t* rest   = l.engine.rest(&length);
        CHECK(rest != nullptr && length > down.size() - l.socket);
        l.toClient.insert(l.toClient.end(), rest, rest + length); // what AsyncTCP does with it
        l.clientReads();
        CHECK(l.atClient == down);
        CHECK(l.clientError == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY);
    }
    {
        Link l(makeContext());
        l.handshake();
        CHECK(l.engine.write((const uint8_t*)"short", 5) == 5);
        l.engine.closeNotify();
        size_t length = 1;
        l.engine.rest(&length);
        CHECK(length == 0);
    }
}

int main()
{
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&drbg);
    CHECK(mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy, nullptr, 0) == 0);

    certificate();
    transfer(SIZE_MAX, SIZE_MAX);
    transfer(1, 1436);
    transfer(1436, 577);
    window();
    resumption();
    replaced();
    refused();
    closing();

    mbedtls_ctr_drbg_free(&drbg);
    mbedtls_entropy_free(&entropy);
    printf(failures ? "TLS engine: %d checks FAILED\n" : "TLS engine: all checks passed\n", failures);
    return failures ? 1 : 0;
}
