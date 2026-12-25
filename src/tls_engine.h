/*
 *  tls_engine.h - The server side of TLS, without a socket and without Arduino.
 *
 *  Octets go in with process(), octets come out through a sink, plain text is
 *  delivered through a callback. src/tls_transport.cpp ties that to AsyncTCP,
 *  test/tls_engine_test.cpp to a client in the same process.
 *
 *  Single threaded by design: on the device everything here runs in the
 *  async_tcp task.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include <memory>
#include <vector>

#include <mbedtls/pk.h>
#include <mbedtls/ssl.h>
#include <mbedtls/ssl_ticket.h>
#include <mbedtls/x509_crt.h>

/** Random source in the shape mbedTLS wants it. */
typedef int (*TlsRandom)(void*, unsigned char*, size_t);

/** What a self made certificate says. */
struct TlsSelfSigned
{
    const char*    commonName = nullptr;
    const char*    dns[2]     = {nullptr, nullptr};
    const uint8_t* ipv4       = nullptr; ///< four octets, or nullptr
    const char*    notBefore  = nullptr; ///< YYYYMMDDhhmmss, UTC
    const char*    notAfter   = nullptr;
};

/**
 * A fresh P-256 key with a certificate signed by itself, both as DER.
 *
 * Deliberately no CA certificate: whoever imports it as trusted then trusts
 * this one device, and not everything a key read from its flash could sign.
 *
 * @return 0, or an mbedTLS error
 */
int tlsCreateSelfSigned(const TlsSelfSigned& what, TlsRandom random,
                        std::vector<uint8_t>& certificate, std::vector<uint8_t>& key);

/**
 * Certificate, key and session tickets - everything connections share.
 *
 * Held by a shared_ptr in every session, so a certificate can be replaced
 * while connections on the old one are still open.
 */
class TlsContext
{
public:
    /**
     * @param certificate DER, or PEM with its terminating NUL (a whole chain)
     * @param key         DER, or PEM with its terminating NUL
     * @param error       receives the mbedTLS error when the result is empty
     */
    static std::shared_ptr<TlsContext> create(const std::vector<uint8_t>& certificate,
                                              const std::vector<uint8_t>& key,
                                              TlsRandom random, int& error);
    ~TlsContext();

    TlsContext(const TlsContext&) = delete;
    TlsContext& operator=(const TlsContext&) = delete;

    const mbedtls_x509_crt& certificate() const { return _certificate; }

private:
    friend class TlsEngine;

    TlsContext();

    static int ticketParse(void* self, mbedtls_ssl_session* session, unsigned char* data, size_t length);
    static int ticketWrite(void* self, const mbedtls_ssl_session* session, unsigned char* start,
                           const unsigned char* end, size_t* length, uint32_t* lifetime);

    mbedtls_ssl_config         _config;
    mbedtls_x509_crt           _certificate;
    mbedtls_pk_context         _key;
    mbedtls_ssl_ticket_context _tickets;
    bool                       _ticketHit = false;
};

class TlsEngine
{
public:
    /** Hand octets to the network. @return how many it took, the rest is kept here */
    typedef size_t (*Sink)(void* arg, const uint8_t* data, size_t length);
    /** Plain text from the peer. The buffer may be modified. */
    typedef void (*Deliver)(void* arg, uint8_t* data, size_t length);

    enum Status
    {
        OPEN,   ///< carry on
        CLOSED, ///< the peer or closeNotify() ended the session
        FAILED, ///< protocol or handshake error, see error()
    };

    /**
     * Plain text on its way that the peer has not acknowledged yet.
     *
     * ESPAsyncWebServer wants room for a whole chunk of two segments before
     * it produces one, and keeps two chunks in flight. Passing on what lwIP
     * has free, less the record overhead, would leave room for one - and
     * every chunk would then wait for a delayed ACK. What does not fit into
     * the socket is kept here until it does.
     */
    static const size_t WINDOW = 6144;

    TlsEngine(std::shared_ptr<TlsContext> context, Sink sink, Deliver deliver, void* arg);
    ~TlsEngine();

    TlsEngine(const TlsEngine&) = delete;
    TlsEngine& operator=(const TlsEngine&) = delete;

    /** @return 0, or an mbedTLS error, usually out of memory */
    int begin();

    /** Take in octets from the network: handshake, then plain text. */
    Status process(const uint8_t* data, size_t length);

    /** The handshake is done, whatever became of the session since. */
    bool established() const { return _established; }
    /** write() has failed: nothing more will come, close the connection. */
    bool failed() const { return _error != 0; }
    bool resumed() const { return _resumed; }
    int  error() const { return _error; }

    /** How much write() takes right now. */
    size_t space() const;
    size_t write(const uint8_t* data, size_t length);

    /** Try again to hand over what the network did not take. */
    void flush();

    /**
     * The peer has acknowledged this many octets of the connection.
     *
     * @return the plain text of the records that are complete with it. Zero
     *         for the handshake: ESPAsyncWebServer takes any acknowledgement
     *         as one for its response.
     */
    size_t acknowledged(size_t length);

    /** Tell the peer that nothing more follows. Safe to call repeatedly. */
    void closeNotify();

    /**
     * What the network has not taken yet. The web server closes as soon as it
     * has written its last piece, so this is not always empty then, and the
     * peer can read nothing of a record that is cut off.
     */
    const uint8_t* rest(size_t* length) const
    {
        *length = _pendingLength;
        return _pending;
    }

private:
    enum State { HANDSHAKE, READY, ENDED };

    struct Record { uint32_t end; uint16_t plain; };

    static const size_t RECORDS     = 16;
    static const size_t READ_BUFFER = 4096;

    static int bioSend(void* self, const unsigned char* data, size_t length);
    static int bioReceive(void* self, unsigned char* out, size_t length);

    Status fail(int error);
    bool   keep(const uint8_t* data, size_t length);

    std::shared_ptr<TlsContext> _context;
    Sink                 _sink;
    Deliver              _deliver;
    void*                _arg;
    mbedtls_ssl_context  _ssl;
    State                _state   = HANDSHAKE;
    bool                 _established = false;
    bool                 _resumed = false;
    int                  _error   = 0;
    const uint8_t*       _in       = nullptr;
    size_t               _inLength = 0;
    uint8_t*             _read     = nullptr;

    uint8_t*             _pending       = nullptr; ///< encrypted, not taken by the network yet
    size_t               _pendingLength = 0;
    size_t               _pendingSize   = 0;
    uint32_t             _rawOut        = 0;       ///< octets produced, both counters wrap
    uint32_t             _rawAcked      = 0;
    size_t               _unacked       = 0;       ///< plain text in _records
    Record               _records[RECORDS] = {};
    size_t               _first         = 0;
    size_t               _count         = 0;
};
