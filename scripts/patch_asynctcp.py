"""Gives AsyncTCP a place to put TLS.

AsyncTCP has no TLS server on the ESP32. ESPAsyncWebServer talks to an
AsyncClient through plain, non virtual methods, so a layer in between has to
sit inside AsyncClient itself: below add() and space(), above the receive and
acknowledge callbacks.

The patch adds only that place, an AsyncClientFilter an AsyncClient may have.
What it does is src/tls_transport.cpp. A client without a filter behaves
exactly as before.

The version in platformio.ini is pinned, because the anchors below are text
of that version. An anchor that is not found stops the build: a library with
half of this patch would compile and serve garbage.
"""

import hashlib
import os
import shutil
import sys

Import("env")  # noqa: F821  (injected by SCons)

LIBRARY = os.path.join(
    env["PROJECT_LIBDEPS_DIR"],  # noqa: F821
    env["PIOENV"],  # noqa: F821
    "AsyncTCP",
)
STAMP = os.path.join(LIBRARY, ".sbip-patch-stamp")
SCRIPT = os.path.join(env["PROJECT_DIR"], "scripts", "patch_asynctcp.py")  # noqa: F821

HEADER_EDITS = (
    (
        "class AsyncClientImpl;\nclass AsyncServerImpl;\n",
        "class AsyncClientImpl;\nclass AsyncServerImpl;\n"
        "\n"
        "// sbip: a layer between the connection and its callbacks, scripts/patch_asynctcp.py.\n"
        "// All of it is called from the async_tcp task.\n"
        "class AsyncClientFilter {\n"
        "public:\n"
        "  virtual ~AsyncClientFilter() {}\n"
        "  // Data from the network. Returns false when the filter no longer exists.\n"
        "  virtual bool received(AsyncClient *client, const uint8_t *data, size_t len) = 0;\n"
        "  // The peer has acknowledged len octets. Returns what that is for the application.\n"
        "  virtual size_t acknowledged(AsyncClient *client, size_t len) = 0;\n"
        "  virtual size_t space() const = 0;\n"
        "  virtual size_t add(AsyncClient *client, const char *data, size_t len) = 0;\n"
        "  // Regularly while connected. Returns false when it has closed the client.\n"
        "  virtual bool poll(AsyncClient *client) = 0;\n"
        "  // Last chance to send before the connection is closed.\n"
        "  virtual void closing(AsyncClient *client) = 0;\n"
        "  // What the socket had no room for by then. It is copied, and sent before the FIN.\n"
        "  virtual const uint8_t *rest(size_t *len) const = 0;\n"
        "  // The client is being destroyed and will not call again.\n"
        "  virtual void release() = 0;\n"
        "};\n",
    ),
    (
        "  tcp_pcb *pcb();\n",
        "  tcp_pcb *pcb();\n"
        "\n"
        "  // sbip: for the filter, past itself. rawAdd() is followed by send().\n"
        "  void setFilter(AsyncClientFilter *filter);\n"
        "  size_t rawAdd(const char *data, size_t size);\n"
        "  void deliver(void *data, size_t len);\n",
    ),
)

SOURCE_EDITS = (
    (
        "// Callback when a connection is established.  pcb is already bound to the client.\n",
        "// sbip: the end of a connection whose filter still had something to send.  The client\n"
        "// is gone by then, so this belongs to the pcb.  All of it runs in LwIP context.\n"
        "struct lingering_t {\n"
        "  size_t length;\n"
        "  size_t sent;\n"
        "  uint8_t polls;\n"
        "  uint8_t data[1];\n"
        "};\n"
        "\n"
        "static err_t _linger_send(void *arg, tcp_pcb *pcb) {\n"
        "  lingering_t *l = reinterpret_cast<lingering_t *>(arg);\n"
        "  size_t n = std::min(l->length - l->sent, static_cast<size_t>(tcp_sndbuf(pcb)));\n"
        "  if (n && tcp_write(pcb, l->data + l->sent, n, TCP_WRITE_FLAG_COPY) == ERR_OK) {\n"
        "    l->sent += n;\n"
        "  }\n"
        "  if (l->sent < l->length) {\n"
        "    tcp_output(pcb);\n"
        "    return ERR_OK;\n"
        "  }\n"
        "  ::free(l);\n"
        "  _reset_tcp_callbacks(pcb, NULL);\n"
        "  if (tcp_close(pcb) != ERR_OK) {\n"
        "    tcp_abort(pcb);\n"
        "    return ERR_ABRT;\n"
        "  }\n"
        "  return ERR_OK;\n"
        "}\n"
        "\n"
        "static err_t _linger_sent(void *arg, tcp_pcb *pcb, uint16_t len) {\n"
        "  return _linger_send(arg, pcb);\n"
        "}\n"
        "\n"
        "// Every second: for the case that LwIP was out of memory with nothing on its way.\n"
        "static err_t _linger_poll(void *arg, tcp_pcb *pcb) {\n"
        "  if (++reinterpret_cast<lingering_t *>(arg)->polls < 10) {\n"
        "    return _linger_send(arg, pcb);\n"
        "  }\n"
        "  ::free(arg);\n"
        "  _reset_tcp_callbacks(pcb, NULL);\n"
        "  tcp_abort(pcb);\n"
        "  return ERR_ABRT;\n"
        "}\n"
        "\n"
        "static err_t _linger_recv(void *arg, tcp_pcb *pcb, pbuf *pb, err_t err) {\n"
        "  if (pb) {\n"
        "    tcp_recved(pcb, pb->tot_len);\n"
        "    pbuf_free(pb);\n"
        "  }\n"
        "  return ERR_OK;\n"
        "}\n"
        "\n"
        "static void _linger_error(void *arg, err_t err) {\n"
        "  ::free(arg);\n"
        "}\n"
        "\n"
        "// Returns false when there is no memory for it.  The caller aborts then: better a\n"
        "// connection reset than an answer that ends early.\n"
        "static bool _linger(tcp_pcb *pcb, const uint8_t *data, size_t len) {\n"
        "  lingering_t *l = reinterpret_cast<lingering_t *>(malloc(sizeof(lingering_t) + len));\n"
        "  if (!l) {\n"
        "    return false;\n"
        "  }\n"
        "  l->length = len;\n"
        "  l->sent = 0;\n"
        "  l->polls = 0;\n"
        "  memcpy(l->data, data, len);\n"
        "  tcp_arg(pcb, l);\n"
        "  tcp_sent(pcb, &_linger_sent);\n"
        "  tcp_recv(pcb, &_linger_recv);\n"
        "  tcp_err(pcb, &_linger_error);\n"
        "  tcp_poll(pcb, &_linger_poll, 2);\n"
        "  tcp_output(pcb);\n"
        "  return true;\n"
        "}\n"
        "\n"
        "// Callback when a connection is established.  pcb is already bound to the client.\n",
    ),
    (
        "  AsyncClient *_facade;  // nulled once the application's object is destroyed\n",
        "  AsyncClient *_facade;  // nulled once the application's object is destroyed\n"
        "  AsyncClientFilter *_filter = nullptr;  // sbip: released with the facade\n",
    ),
    (
        "  _impl->close();\n"
        "  // Detach: queued events and LwIP callbacks may still reach the implementation, but\n",
        "  _impl->close();\n"
        "  if (_impl->_filter) {  // sbip\n"
        "    AsyncClientFilter *filter = _impl->_filter;\n"
        "    _impl->_filter = nullptr;\n"
        "    filter->release();\n"
        "  }\n"
        "  // Detach: queued events and LwIP callbacks may still reach the implementation, but\n",
    ),
    (
        "    return;  // no pcb, lookup or event to clear: skip LwIP, which may not be started yet\n"
        "  }\n",
        "    return;  // no pcb, lookup or event to clear: skip LwIP, which may not be started yet\n"
        "  }\n"
        "  if (_filter && _facade && _pcb) {  // sbip\n"
        "    _filter->closing(_facade);\n"
        "  }\n"
        "  size_t rest_len = 0;\n"
        "  const uint8_t *rest = _filter ? _filter->rest(&rest_len) : NULL;\n",
    ),
    (
        "      _reset_tcp_callbacks(_pcb, this);\n"
        "      if (tcp_close(_pcb) != ERR_OK) {\n"
        "        tcp_abort(_pcb);  // we do not permit failure here\n"
        "      }\n"
        "      _pcb = nullptr;  // now the property of LwIP\n",
        "      _reset_tcp_callbacks(_pcb, this);\n"
        "      if (rest_len && (_pcb->state == ESTABLISHED || _pcb->state == CLOSE_WAIT)) {  // sbip\n"
        "        if (!_linger(_pcb, rest, rest_len)) {\n"
        "          tcp_abort(_pcb);\n"
        "        }\n"
        "      } else if (tcp_close(_pcb) != ERR_OK) {\n"
        "        tcp_abort(_pcb);  // we do not permit failure here\n"
        "      }\n"
        "      _pcb = nullptr;  // now the property of LwIP\n",
    ),
    (
        "  if (st == ESTABLISHED || st == CLOSE_WAIT) {\n"
        "    return tcp_sndbuf(_pcb);\n",
        "  if (st == ESTABLISHED || st == CLOSE_WAIT) {\n"
        "    if (_filter) {  // sbip\n"
        "      return _filter->space();\n"
        "    }\n"
        "    return tcp_sndbuf(_pcb);\n",
    ),
    (
        "size_t AsyncClientImpl::add(const char *data, size_t size, uint8_t apiflags) {\n"
        "  if (size == 0 || data == NULL) {\n    return 0;\n  }\n",
        "size_t AsyncClientImpl::add(const char *data, size_t size, uint8_t apiflags) {\n"
        "  if (size == 0 || data == NULL) {\n    return 0;\n  }\n"
        "  if (_filter) {  // sbip\n"
        "    return (_facade && _pcb) ? _filter->add(_facade, data, size) : 0;\n"
        "  }\n",
    ),
    (
        "size_t AsyncClientImpl::write(const char *data, size_t size, uint8_t apiflags) {\n"
        "  if (size == 0 || data == NULL) {\n    return 0;\n  }\n",
        "size_t AsyncClientImpl::write(const char *data, size_t size, uint8_t apiflags) {\n"
        "  if (size == 0 || data == NULL) {\n    return 0;\n  }\n"
        "  if (_filter) {  // sbip\n"
        "    size_t written = add(data, size, apiflags);\n"
        "    if (written) {\n"
        "      send();\n"
        "    }\n"
        "    return written;\n"
        "  }\n",
    ),
    (
        "  if (_sent_cb) {\n"
        "    async_tcp_log_elapsed(\"onAck\", _sent_cb(_sent_cb_arg, _facade, len, time));\n",
        "  size_t acked = len;\n"
        "  if (_filter) {  // sbip\n"
        "    acked = _filter->acknowledged(_facade, len);\n"
        "    if (!acked) {\n"
        "      return ERR_OK;\n"
        "    }\n"
        "  }\n"
        "  if (_sent_cb) {\n"
        "    async_tcp_log_elapsed(\"onAck\", _sent_cb(_sent_cb_arg, _facade, acked, time));\n",
    ),
    (
        "int8_t AsyncClientImpl::_recv(tcp_pcb *pcb, pbuf *pb, int8_t err) {\n",
        "int8_t AsyncClientImpl::_recv(tcp_pcb *pcb, pbuf *pb, int8_t err) {\n"
        "  if (_filter) {  // sbip\n"
        "    // The filter takes everything at once, so the window opens right away. It may\n"
        "    // close or destroy the client on the way; the event keeps this object alive.\n"
        "    if (pb && _pcb == pcb) {\n"
        "      _tcp_recved(this, pb->tot_len);\n"
        "    }\n"
        "    for (pbuf *b = pb; b != NULL && _pcb == pcb && _facade; b = b->next) {\n"
        "      if (!_filter->received(_facade, reinterpret_cast<const uint8_t *>(b->payload), b->len)) {\n"
        "        break;\n"
        "      }\n"
        "    }\n"
        "    if (pb) {\n"
        "      pbuf_free(pb);\n"
        "    }\n"
        "    return ERR_OK;\n"
        "  }\n",
    ),
    (
        "  uint32_t now = millis();\n\n  // RX Timeout\n",
        "  if (_filter && _facade && !_filter->poll(_facade)) {  // sbip\n"
        "    return ERR_OK;\n"
        "  }\n"
        "\n"
        "  uint32_t now = millis();\n\n  // RX Timeout\n",
    ),
    (
        "void AsyncClient::close() {\n  _impl->close();\n}\n",
        "void AsyncClient::close() {\n  _impl->close();\n}\n"
        "\n"
        "// sbip: for the filter\n"
        "void AsyncClient::setFilter(AsyncClientFilter *filter) {\n"
        "  _impl->_filter = filter;\n"
        "}\n"
        "\n"
        "size_t AsyncClient::rawAdd(const char *data, size_t size) {\n"
        "  AsyncClientImpl *impl = _impl.get();\n"
        "  size_t added = 0;\n"
        "  with_tcp_core_lock([&]() -> err_t {\n"
        "    if (!impl->_pcb || (impl->_pcb->state != ESTABLISHED && impl->_pcb->state != CLOSE_WAIT)) {\n"
        "      return ERR_CONN;\n"
        "    }\n"
        "    size = std::min(size, static_cast<size_t>(tcp_sndbuf(impl->_pcb)));\n"
        "    if (size && tcp_write(impl->_pcb, data, size, TCP_WRITE_FLAG_COPY) == ERR_OK) {\n"
        "      added = size;\n"
        "    }\n"
        "    return ERR_OK;\n"
        "  });\n"
        "  return added;\n"
        "}\n"
        "\n"
        "void AsyncClient::deliver(void *data, size_t len) {\n"
        "  // The callback may destroy this object, but not the implementation.\n"
        "  auto impl = _impl;\n"
        "  if (impl->_recv_cb) {\n"
        "    impl->_recv_cb(impl->_recv_cb_arg, this, data, len);\n"
        "  }\n"
        "}\n",
    ),
)


def stop(message):
    sys.stderr.write("\npatch_asynctcp.py: " + message + "\n\n")
    env.Exit(1)  # noqa: F821


def patch(name, edits):
    path = os.path.join(LIBRARY, "src", name)

    with open(path, "r", encoding="utf-8", newline="") as handle:
        text = handle.read()

    crlf = "\r\n" in text
    text = text.replace("\r\n", "\n")

    for old, new in edits:
        if text.count(old) != 1:
            stop(
                "%s is not the version this patch was written for "
                "(anchor found %d times):\n\n%s" % (name, text.count(old), old)
            )
        text = text.replace(old, new)

    return path, text.replace("\n", "\r\n") if crlf else text


def main():
    if not os.path.isdir(LIBRARY):
        return

    with open(SCRIPT, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()

    if os.path.isfile(STAMP):
        with open(STAMP, "r", encoding="utf-8") as handle:
            if handle.read().strip() == digest:
                return

        # Same as in patch_knx.py: the anchors are gone, only a fresh copy helps.
        shutil.rmtree(LIBRARY, ignore_errors=True)
        stop(
            "AsyncTCP was patched by an older version of this script.\n"
            "It has been removed - run the build again and PlatformIO will "
            "fetch and patch a fresh copy."
        )

    # Both files are prepared before either is written.
    done = [patch("AsyncTCP.h", HEADER_EDITS), patch("AsyncTCP.cpp", SOURCE_EDITS)]

    for path, text in done:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)

    with open(STAMP, "w", encoding="utf-8") as handle:
        handle.write(digest)

    print("patch_asynctcp.py: AsyncClient takes a filter, for TLS")


main()
