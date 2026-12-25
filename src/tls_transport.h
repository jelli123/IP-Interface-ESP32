/*
 *  tls_transport.h - TLS under an AsyncClient.
 *
 *  Sits in the place scripts/patch_asynctcp.py makes for it. The web server
 *  above does not notice: it reads and writes plain text and gets its
 *  acknowledgements in plain text octets.
 */
#pragma once

#include <Arduino.h>
#include <AsyncTCP.h>

#include <memory>

#include "tls_engine.h"

struct TlsStats
{
    uint32_t active       = 0; ///< open connections
    uint32_t peak         = 0;
    uint32_t full         = 0; ///< handshakes with key exchange and signature
    uint32_t resumed      = 0; ///< handshakes shortened by a session ticket
    uint32_t failed       = 0; ///< handshakes that did not finish
    uint32_t rejected     = 0; ///< turned away, too many at once or out of memory
    uint32_t maxFullMs    = 0; ///< computing time of the slowest full handshake
    uint32_t maxResumedMs = 0;
    int      lastError    = 0; ///< mbedTLS error of the last failed one
};

class TlsTransport : public AsyncClientFilter
{
public:
    /**
     * Put TLS under a connection that was just accepted.
     *
     * @return false if there is no room for another one. The caller still
     *         owns the client then and has to get rid of it.
     */
    static bool attach(AsyncClient* client, std::shared_ptr<TlsContext> context, size_t maxConnections);

    static const TlsStats& stats() { return _stats; }

    bool   received(AsyncClient* client, const uint8_t* data, size_t length) override;
    size_t acknowledged(AsyncClient* client, size_t length) override;
    size_t space() const override { return _engine.space(); }
    size_t add(AsyncClient* client, const char* data, size_t length) override;
    bool   poll(AsyncClient* client) override;
    void   closing(AsyncClient* client) override;
    const uint8_t* rest(size_t* length) const override { return _engine.rest(length); }
    void   release() override;

private:
    TlsTransport(AsyncClient* client, std::shared_ptr<TlsContext> context);
    ~TlsTransport() override;

    static void   pause();
    static size_t sink(void* self, const uint8_t* data, size_t length);
    static void   deliver(void* self, uint8_t* data, size_t length);

    static TlsStats _stats;

    AsyncClient* _client;
    TlsEngine    _engine;
    uint32_t     _computing = 0;     ///< microseconds spent on the handshake
    bool         _ready     = false;
    bool         _busy      = false; ///< inside received(), do not delete
    bool         _released  = false;
};
