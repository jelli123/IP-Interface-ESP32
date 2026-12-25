/*
 *  tls_transport.cpp - TLS under an AsyncClient.
 */

#include "tls_transport.h"

#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include <new>

TlsStats TlsTransport::_stats;

TlsTransport::TlsTransport(AsyncClient* client, std::shared_ptr<TlsContext> context)
    : _client(client), _engine(context, sink, deliver, this)
{
    _stats.active++;
    if (_stats.active > _stats.peak) _stats.peak = _stats.active;
}

TlsTransport::~TlsTransport()
{
    _stats.active--;
}

bool TlsTransport::attach(AsyncClient* client, std::shared_ptr<TlsContext> context, size_t maxConnections)
{
    if (!context || _stats.active >= maxConnections)
    {
        _stats.rejected++;
        return false;
    }

    TlsTransport* transport = new (std::nothrow) TlsTransport(client, context);
    int           error     = (transport != nullptr) ? transport->_engine.begin() : MBEDTLS_ERR_SSL_ALLOC_FAILED;

    if (error != 0)
    {
        _stats.rejected++;
        _stats.lastError = error;
        delete transport;
        return false;
    }

    client->setFilter(transport);
    return true;
}

size_t TlsTransport::sink(void* self, const uint8_t* data, size_t length)
{
    AsyncClient* client = ((TlsTransport*)self)->_client;
    return (client != nullptr) ? client->rawAdd((const char*)data, length) : 0;
}

void TlsTransport::deliver(void* self, uint8_t* data, size_t length)
{
    AsyncClient* client = ((TlsTransport*)self)->_client;
    if (client != nullptr) client->deliver(data, length);
}

/*
 * Let the idle task of this core have its turn.
 *
 * The task watchdog restarts the device when that task has not run for five
 * seconds. This one is above it, and a full handshake computes for 0.4 s, so
 * a dozen of them in a row were enough. AsyncTCP does report to the watchdog
 * after every event, but only for itself.
 *
 * Two ticks out of fifty milliseconds, and at most one full handshake late.
 */
void TlsTransport::pause()
{
    static uint32_t last = 0;

    if (millis() - last < 50) return;
    vTaskDelay(2);
    last = millis();
}

/*
 * The web server may close the connection from inside deliver(), and closing
 * destroys the request, the client and this object with it. release() leaves
 * the last step to us in that case.
 */
bool TlsTransport::received(AsyncClient* client, const uint8_t* data, size_t length)
{
    _busy = true;

    uint32_t          started = micros();
    TlsEngine::Status status  = _engine.process(data, length);

    if (!_ready)
    {
        // Includes the first request when it came along with the end of the
        // handshake. That is rare, and this is a figure for a human to read.
        _computing += micros() - started;

        if (_engine.established())
        {
            uint32_t& worst = _engine.resumed() ? _stats.maxResumedMs : _stats.maxFullMs;
            (_engine.resumed() ? _stats.resumed : _stats.full)++;
            if (_computing / 1000 > worst) worst = _computing / 1000;
            _ready = true;
        }
        else if (_engine.failed())
        {
            _stats.failed++;
            _stats.lastError = _engine.error();
        }
    }

    if (!_released)
    {
        client->send();
        if (status != TlsEngine::OPEN) client->close(); // may release as well
    }

    _busy = false;

    bool alive = !_released;
    if (!alive) delete this;

    pause(); // with the answer on its way
    return alive;
}

size_t TlsTransport::acknowledged(AsyncClient* client, size_t length)
{
    size_t plain = _engine.acknowledged(length);
    client->send();
    pause();
    return plain;
}

size_t TlsTransport::add(AsyncClient*, const char* data, size_t length)
{
    return _engine.write((const uint8_t*)data, length);
}

bool TlsTransport::poll(AsyncClient* client)
{
    if (_engine.failed())
    {
        client->close();
        return false;
    }
    _engine.flush();
    client->send();
    return true;
}

void TlsTransport::closing(AsyncClient*)
{
    _engine.closeNotify();
    _engine.flush();
}

void TlsTransport::release()
{
    _client   = nullptr;
    _released = true;
    if (!_busy) delete this;
}
