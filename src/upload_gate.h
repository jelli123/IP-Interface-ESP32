/*
 *  upload_gate.h - One upload at a time, and only by the request it belongs to.
 *
 *  ESPAsyncWebServer hands the body of a request to its handler while it is
 *  still arriving. The middleware, and with it the password, comes only after
 *  the last octet. A handler therefore has to look at who is calling before
 *  it takes the first block, and every later block has to be told apart from
 *  one of somebody else: what an upload has collected so far is global.
 *
 *  All of this runs in the async_tcp task.
 */
#pragma once

#include <ESPAsyncWebServer.h>

class UploadGate
{
public:
    typedef void (*Abandoned)();

    /** @param abandoned called when the client leaves before close() */
    explicit UploadGate(Abandoned abandoned) : _abandoned(abandoned) {}

    /** The first block of a file. @return false while another upload runs */
    bool open(AsyncWebServerRequest* request)
    {
        if (_owner == request) return true; // a second file in the same request
        if (_owner != nullptr) return false;

        _owner = request;
        request->onDisconnect([this, request]() {
            if (_owner != request) return;
            _owner = nullptr;
            _abandoned();
        });
        return true;
    }

    /** Whether a block, or the answer at the end, belongs to this upload. */
    bool holds(const AsyncWebServerRequest* request) const { return _owner == request; }

    /** The upload is complete, for better or worse. */
    void close() { _owner = nullptr; }

private:
    const AsyncWebServerRequest* _owner = nullptr;
    Abandoned                    _abandoned;
};
