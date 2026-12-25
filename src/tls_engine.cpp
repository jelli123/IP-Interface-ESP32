/*
 *  tls_engine.cpp - The server side of TLS, without a socket and without Arduino.
 */

#include "tls_engine.h"

#include <string.h>

#include <algorithm>
#include <new>

#include <mbedtls/asn1.h>
#include <mbedtls/ecp.h>
#include <mbedtls/oid.h>
#include <mbedtls/platform.h>
#include <mbedtls/platform_util.h>

/* ------------------------------------------------------------------------- *
 * Self made certificate
 * ------------------------------------------------------------------------- */

int tlsCreateSelfSigned(const TlsSelfSigned& what, TlsRandom random,
                        std::vector<uint8_t>& certificate, std::vector<uint8_t>& key)
{
    mbedtls_pk_context     pk;
    mbedtls_x509write_cert crt;
    mbedtls_pk_init(&pk);
    mbedtls_x509write_crt_init(&crt);

    char    subject[80];
    uint8_t serial[16];
    uint8_t buffer[1024];

    // Alternative names: up to two host names and an address.
    mbedtls_x509_san_list names[3];
    size_t                count = 0;
    memset(names, 0, sizeof(names));

    for (const char* dns : what.dns)
    {
        if (dns == nullptr) continue;
        names[count].node.type = MBEDTLS_X509_SAN_DNS_NAME;
        names[count].node.san.unstructured_name.p   = (unsigned char*)dns;
        names[count].node.san.unstructured_name.len = strlen(dns);
        count++;
    }
    if (what.ipv4 != nullptr)
    {
        names[count].node.type = MBEDTLS_X509_SAN_IP_ADDRESS;
        names[count].node.san.unstructured_name.p   = (unsigned char*)what.ipv4;
        names[count].node.san.unstructured_name.len = 4;
        count++;
    }
    for (size_t i = 1; i < count; i++) names[i - 1].next = &names[i];

    mbedtls_asn1_sequence usage;
    memset(&usage, 0, sizeof(usage));
    usage.buf.tag = MBEDTLS_ASN1_OID;
    usage.buf.p   = (unsigned char*)MBEDTLS_OID_SERVER_AUTH;
    usage.buf.len = MBEDTLS_OID_SIZE(MBEDTLS_OID_SERVER_AUTH);

    int rc = snprintf(subject, sizeof(subject), "CN=%s,O=Selfbus KNX/IP", what.commonName);
    rc = (rc < 0 || (size_t)rc >= sizeof(subject)) ? MBEDTLS_ERR_X509_BAD_INPUT_DATA : 0;

    if (rc == 0) rc = mbedtls_pk_setup(&pk, mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY));
    if (rc == 0) rc = mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1, mbedtls_pk_ec(pk), random, nullptr);
    if (rc == 0) rc = random(nullptr, serial, sizeof(serial));

    if (rc == 0)
    {
        // Positive and of full length, whatever the generator said.
        serial[0] = (serial[0] & 0x7F) | 0x40;

        mbedtls_x509write_crt_set_version(&crt, MBEDTLS_X509_CRT_VERSION_3);
        mbedtls_x509write_crt_set_md_alg(&crt, MBEDTLS_MD_SHA256);
        mbedtls_x509write_crt_set_subject_key(&crt, &pk);
        mbedtls_x509write_crt_set_issuer_key(&crt, &pk);
        rc = mbedtls_x509write_crt_set_serial_raw(&crt, serial, sizeof(serial));
    }
    if (rc == 0) rc = mbedtls_x509write_crt_set_subject_name(&crt, subject);
    if (rc == 0) rc = mbedtls_x509write_crt_set_issuer_name(&crt, subject);
    if (rc == 0) rc = mbedtls_x509write_crt_set_validity(&crt, what.notBefore, what.notAfter);
    if (rc == 0) rc = mbedtls_x509write_crt_set_basic_constraints(&crt, 0, -1);
    if (rc == 0) rc = mbedtls_x509write_crt_set_key_usage(&crt, MBEDTLS_X509_KU_DIGITAL_SIGNATURE);
    if (rc == 0) rc = mbedtls_x509write_crt_set_ext_key_usage(&crt, &usage);
    if (rc == 0 && count > 0) rc = mbedtls_x509write_crt_set_subject_alternative_name(&crt, names);

    // Both writers fill the buffer from its end and return the length.
    if (rc == 0)
    {
        rc = mbedtls_x509write_crt_der(&crt, buffer, sizeof(buffer), random, nullptr);
        if (rc > 0)
        {
            certificate.assign(buffer + sizeof(buffer) - rc, buffer + sizeof(buffer));
            rc = mbedtls_pk_write_key_der(&pk, buffer, sizeof(buffer));
        }
        if (rc > 0)
        {
            key.assign(buffer + sizeof(buffer) - rc, buffer + sizeof(buffer));
            rc = 0;
        }
    }

    mbedtls_platform_zeroize(buffer, sizeof(buffer));
    mbedtls_x509write_crt_free(&crt);
    mbedtls_pk_free(&pk);
    return rc;
}

/* ------------------------------------------------------------------------- *
 * Context
 * ------------------------------------------------------------------------- */

namespace
{
/*
 * Forward secrecy and authenticated encryption only, AES-128 first: it is the
 * cheaper one, and nothing this device shows needs more. RSA is there for
 * certificates from outside.
 */
const int SUITES[] = {
    MBEDTLS_TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256,
    MBEDTLS_TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256,
    MBEDTLS_TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384,
    MBEDTLS_TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384,
    0,
};

/*
 * Not longer than a working day. The ticket key lives in RAM, so a restart
 * ends every session anyway.
 */
const uint32_t TICKET_LIFETIME = 12 * 3600;
} // namespace

TlsContext::TlsContext()
{
    mbedtls_ssl_config_init(&_config);
    mbedtls_x509_crt_init(&_certificate);
    mbedtls_pk_init(&_key);
    mbedtls_ssl_ticket_init(&_tickets);
}

TlsContext::~TlsContext()
{
    mbedtls_ssl_config_free(&_config);
    mbedtls_ssl_ticket_free(&_tickets);
    mbedtls_pk_free(&_key);
    mbedtls_x509_crt_free(&_certificate);
}

int TlsContext::ticketParse(void* self, mbedtls_ssl_session* session, unsigned char* data, size_t length)
{
    TlsContext* context = (TlsContext*)self;
    int rc = mbedtls_ssl_ticket_parse(&context->_tickets, session, data, length);
    if (rc == 0) context->_ticketHit = true;
    return rc;
}

int TlsContext::ticketWrite(void* self, const mbedtls_ssl_session* session, unsigned char* start,
                            const unsigned char* end, size_t* length, uint32_t* lifetime)
{
    return mbedtls_ssl_ticket_write(&((TlsContext*)self)->_tickets, session, start, end, length, lifetime);
}

std::shared_ptr<TlsContext> TlsContext::create(const std::vector<uint8_t>& certificate,
                                               const std::vector<uint8_t>& key,
                                               TlsRandom random, int& error)
{
    error = MBEDTLS_ERR_SSL_ALLOC_FAILED;
    std::shared_ptr<TlsContext> context(new (std::nothrow) TlsContext());
    if (!context) return context;

    TlsContext& c = *context;

    error = mbedtls_x509_crt_parse(&c._certificate, certificate.data(), certificate.size());

    // A positive result is the number of certificates in the chain that could
    // not be read. A chain with a hole does not verify anywhere.
    if (error > 0) error = MBEDTLS_ERR_X509_INVALID_FORMAT;

    if (error == 0)
        error = mbedtls_pk_parse_key(&c._key, key.data(), key.size(), nullptr, 0, random, nullptr);
    if (error == 0)
        error = mbedtls_pk_check_pair(&c._certificate.pk, &c._key, random, nullptr);
    if (error == 0)
        error = mbedtls_ssl_config_defaults(&c._config, MBEDTLS_SSL_IS_SERVER,
                                            MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT);
    if (error == 0)
        error = mbedtls_ssl_conf_own_cert(&c._config, &c._certificate, &c._key);
    if (error == 0)
        error = mbedtls_ssl_ticket_setup(&c._tickets, random, nullptr,
                                         MBEDTLS_CIPHER_AES_256_GCM, TICKET_LIFETIME);
    if (error != 0) return std::shared_ptr<TlsContext>();

    mbedtls_ssl_conf_rng(&c._config, random, nullptr);
    mbedtls_ssl_conf_min_tls_version(&c._config, MBEDTLS_SSL_VERSION_TLS1_2);
    mbedtls_ssl_conf_ciphersuites(&c._config, SUITES);
    mbedtls_ssl_conf_session_tickets_cb(&c._config, ticketWrite, ticketParse, &c);
    return context;
}

/* ------------------------------------------------------------------------- *
 * Session
 * ------------------------------------------------------------------------- */

TlsEngine::TlsEngine(std::shared_ptr<TlsContext> context, Sink sink, Deliver deliver, void* arg)
    : _context(context), _sink(sink), _deliver(deliver), _arg(arg)
{
    mbedtls_ssl_init(&_ssl);
}

TlsEngine::~TlsEngine()
{
    mbedtls_ssl_free(&_ssl);
    mbedtls_free(_pending);
    if (_read != nullptr)
    {
        mbedtls_platform_zeroize(_read, READ_BUFFER);
        mbedtls_free(_read);
    }
}

int TlsEngine::begin()
{
    // Through mbedTLS, which puts it where the record buffers go.
    _read = (uint8_t*)mbedtls_calloc(1, READ_BUFFER);
    if (_read == nullptr) return MBEDTLS_ERR_SSL_ALLOC_FAILED;

    int rc = mbedtls_ssl_setup(&_ssl, &_context->_config);
    if (rc == 0) mbedtls_ssl_set_bio(&_ssl, this, bioSend, bioReceive, nullptr);
    return rc;
}

int TlsEngine::bioReceive(void* self, unsigned char* out, size_t length)
{
    TlsEngine& e = *(TlsEngine*)self;
    if (e._inLength == 0) return MBEDTLS_ERR_SSL_WANT_READ;

    size_t n = std::min(length, e._inLength);
    memcpy(out, e._in, n);
    e._in += n;
    e._inLength -= n;
    return (int)n;
}

/** Append to what waits for the network. A plain buffer, so that running out
 *  of memory ends one connection and not the firmware. */
bool TlsEngine::keep(const uint8_t* data, size_t length)
{
    if (_pendingLength + length > _pendingSize)
    {
        size_t   size  = _pendingLength + length + 512;
        uint8_t* grown = (uint8_t*)mbedtls_calloc(1, size);
        if (grown == nullptr) return false;

        if (_pendingLength > 0) memcpy(grown, _pending, _pendingLength);
        mbedtls_free(_pending);
        _pending     = grown;
        _pendingSize = size;
    }
    memcpy(_pending + _pendingLength, data, length);
    _pendingLength += length;
    return true;
}

/*
 * Never asks mbedTLS to try again: what the network does not take is kept.
 * write() bounds how much that can be.
 */
int TlsEngine::bioSend(void* self, const unsigned char* data, size_t length)
{
    TlsEngine& e = *(TlsEngine*)self;

    e.flush();
    size_t taken = (e._pendingLength == 0) ? e._sink(e._arg, data, length) : 0;
    if (taken < length && !e.keep(data + taken, length - taken)) return MBEDTLS_ERR_SSL_ALLOC_FAILED;

    e._rawOut += (uint32_t)length;
    return (int)length;
}

void TlsEngine::flush()
{
    if (_pendingLength == 0) return;

    size_t taken = std::min(_sink(_arg, _pending, _pendingLength), _pendingLength);
    _pendingLength -= taken;
    if (_pendingLength > 0)
    {
        memmove(_pending, _pending + taken, _pendingLength);
        return;
    }
    mbedtls_free(_pending);
    _pending     = nullptr;
    _pendingSize = 0;
}

TlsEngine::Status TlsEngine::fail(int error)
{
    // mbedTLS has queued its alert by now, the caller closes the connection.
    _error = error;
    _state = ENDED;
    return FAILED;
}

TlsEngine::Status TlsEngine::process(const uint8_t* data, size_t length)
{
    if (_state == ENDED) return CLOSED;

    _in       = data;
    _inLength = length;

    if (_state == HANDSHAKE)
    {
        _context->_ticketHit = false;
        int rc = mbedtls_ssl_handshake(&_ssl);
        if (_context->_ticketHit) _resumed = true;

        if (rc == MBEDTLS_ERR_SSL_WANT_READ || rc == MBEDTLS_ERR_SSL_WANT_WRITE) return OPEN;
        if (rc != 0) return fail(rc);
        _state       = READY;
        _established = true;
    }

    while (true)
    {
        int rc = mbedtls_ssl_read(&_ssl, _read, READ_BUFFER);

        if (rc > 0)
        {
            _deliver(_arg, _read, (size_t)rc);
            if (_state == ENDED) return CLOSED; // closed from within
            continue;
        }
        if (rc == MBEDTLS_ERR_SSL_WANT_READ || rc == MBEDTLS_ERR_SSL_WANT_WRITE) return OPEN;
        if (rc == 0 || rc == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) return CLOSED;
        return fail(rc);
    }
}

size_t TlsEngine::space() const
{
    if (_state != READY || _count == RECORDS || _unacked >= WINDOW) return 0;
    return WINDOW - _unacked;
}

size_t TlsEngine::write(const uint8_t* data, size_t length)
{
    length = std::min(length, space());
    if (length == 0) return 0;

    // One record: the window is smaller than the largest one.
    int rc = mbedtls_ssl_write(&_ssl, data, length);
    if (rc <= 0)
    {
        fail(rc);
        return 0;
    }

    Record& r = _records[(_first + _count) % RECORDS];
    r.end   = _rawOut;
    r.plain = (uint16_t)rc;
    _count++;
    _unacked += (size_t)rc;
    return (size_t)rc;
}

size_t TlsEngine::acknowledged(size_t length)
{
    _rawAcked += (uint32_t)length;
    flush();

    size_t plain = 0;
    while (_count > 0 && (int32_t)(_rawAcked - _records[_first].end) >= 0)
    {
        plain += _records[_first].plain;
        _first = (_first + 1) % RECORDS;
        _count--;
    }
    _unacked -= plain;
    return plain;
}

void TlsEngine::closeNotify()
{
    if (_state == READY) mbedtls_ssl_close_notify(&_ssl);
    _state = ENDED;
}
