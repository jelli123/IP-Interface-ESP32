/*
 *  tls_cert.cpp - The certificate the dashboard is served with.
 */

#include "tls_cert.h"

#include <Preferences.h>
#include <esp_heap_caps.h>
#include <esp_partition.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <mbedtls/error.h>
#include <mbedtls/pem.h>
#include <mbedtls/platform.h>
#include <mbedtls/sha256.h>
#include <nvs_flash.h>
#include <time.h>

#include "interface_config.h"
#include "json_util.h"
#include "knx_secure_crypto.h"
#include "log_buffer.h"
#include "net_manager.h"
#include "time_service.h"
#include "tls_import.h"
#include "tls_transport.h"

namespace
{
const char* PARTITION = "certs";
const char* NAMESPACE = "sbip-tls";

/*
 * Two places, of which KEY_SLOT names the one in use. A new certificate is
 * written completely to the other one first. Whatever goes wrong on the way,
 * a power failure or a full flash, the old one is still there.
 */
const char*   KEY_CERT[2]  = {"cert0", "cert1"};
const char*   KEY_KEY[2]   = {"key0", "key1"};
const char*   KEY_SLOT     = "slot";
const uint8_t SLOT_NUMBER  = 0x01;
const uint8_t SLOT_OWN     = 0x02; ///< uploaded, not made by the device
const uint8_t SLOT_NONE    = 0xFF;

/*
 * Apple refuses a server certificate valid for more than 825 days, and does
 * so without offering a way past it. Everyone else would take ten years.
 */
const time_t VALID_SECONDS = 820L * 86400;

/** Renewed this long before it expires. */
const time_t RENEW_SECONDS = 30L * 86400;

/** An uploaded one is complained about when it is this close. Later than any
 *  ACME client renews, even with the 45 days of Let's Encrypt. */
const time_t WARN_SECONDS = 7L * 86400;

std::shared_ptr<TlsContext> current;
bool                        currentOwn = false;

/* Neither renewed nor complained about again before this, or a full flash
 * would cost every connection a new key. In milliseconds since the start. */
uint32_t quietUntil = 0;

int randomForTls(void*, unsigned char* out, size_t length)
{
    knxsec::random(out, length);
    return 0;
}

/*
 * The prebuilt mbedTLS allocates from internal RAM only. Two record buffers
 * of 16 KiB per connection would use that up with a handful of browser tabs,
 * so anything large goes to PSRAM. The many small allocations are the numbers
 * of the key exchange and stay where they are fast.
 */
void* allocate(size_t count, size_t size)
{
    if (count != 0 && size > SIZE_MAX / count) return nullptr;

    if (count * size >= 1024)
        return heap_caps_calloc_prefer(count, size, 2, MALLOC_CAP_SPIRAM, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    return heap_caps_calloc(count, size, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
}

/** @return the label for Preferences, nullptr for the ordinary NVS */
const char* storePartition()
{
    static const bool own = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_NVS,
                                                     PARTITION) != nullptr;
    return own ? PARTITION : nullptr;
}

bool openStore(Preferences& store, bool readOnly)
{
    if (store.begin(NAMESPACE, readOnly, storePartition())) return true;
    if (storePartition() == nullptr) return false;

    // What the partition holds may be left over from another layout. Only a
    // reason to erase when it is unreadable, not when the namespace is new.
    esp_err_t err = nvs_flash_init_partition(PARTITION);
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND)
    {
        sysLog.println("TLS: formatting the certificate partition");
        nvs_flash_erase_partition(PARTITION);
        return store.begin(NAMESPACE, readOnly, PARTITION);
    }
    return false;
}

bool readBlob(Preferences& store, const char* name, std::vector<uint8_t>& out)
{
    size_t length = store.isKey(name) ? store.getBytesLength(name) : 0;
    out.resize(length);
    return length > 0 && store.getBytes(name, out.data(), length) == length;
}

String errorText(int error)
{
    char text[96];
    mbedtls_strerror(error, text, sizeof(text));
    return String(text);
}

time_t toTime(const mbedtls_x509_time& t)
{
    // Days since 1970 by civil calendar; mktime() would apply the timezone.
    int      y   = t.year - (t.mon <= 2);
    int      era = y / 400;
    unsigned yoe = (unsigned)(y - era * 400);
    unsigned doy = (153 * (t.mon + (t.mon > 2 ? -3 : 9)) + 2) / 5 + t.day - 1;
    unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    time_t   day = (time_t)era * 146097 + (time_t)doe - 719468;
    return day * 86400 + t.hour * 3600 + t.min * 60 + t.sec;
}

void format(time_t when, char out[15])
{
    struct tm utc;
    gmtime_r(&when, &utc);
    strftime(out, 15, "%Y%m%d%H%M%S", &utc);
}

/** Start of the validity while the clock is not set: the day of the build. */
time_t buildDay()
{
    static const char MONTHS[] = "JanFebMarAprMayJunJulAugSepOctNovDec";
    const char        date[]   = __DATE__; // "Dec 25 2026"
    char              month[4] = {date[0], date[1], date[2], 0};
    const char*       found    = strstr(MONTHS, month);

    mbedtls_x509_time t = {};
    t.mon  = found ? (int)(found - MONTHS) / 3 + 1 : 1;
    t.day  = atoi(date + 4);
    t.year = atoi(date + 7);
    return toTime(t);
}

String hostName()
{
    return netManager.deviceName() + ".local";
}

String fingerprint()
{
    const mbedtls_x509_buf& der = current->certificate().raw;
    uint8_t                 digest[32];
    char                    text[sizeof(digest) * 3 + 1];

    mbedtls_sha256(der.p, der.len, digest, 0);
    for (size_t i = 0; i < sizeof(digest); i++) snprintf(text + i * 3, 4, "%02X:", digest[i]);
    text[sizeof(digest) * 3 - 1] = 0;
    return String(text);
}

/** The names and addresses in the certificate, as a JSON array. */
String namesJson(const mbedtls_x509_crt& crt, bool& coversName)
{
    String json = "[";
    coversName  = false;

    for (const mbedtls_x509_sequence* s = &crt.subject_alt_names; s != nullptr && s->buf.p != nullptr; s = s->next)
    {
        int    kind = s->buf.tag & MBEDTLS_ASN1_TAG_VALUE_MASK;
        String name;

        if (kind == MBEDTLS_X509_SAN_DNS_NAME)
        {
            for (size_t i = 0; i < s->buf.len; i++) name += (char)s->buf.p[i];
            if (name.equalsIgnoreCase(hostName())) coversName = true;
        }
        else if (kind == MBEDTLS_X509_SAN_IP_ADDRESS && s->buf.len == 4)
        {
            name = IPAddress(s->buf.p[0], s->buf.p[1], s->buf.p[2], s->buf.p[3]).toString();
        }
        else
        {
            continue;
        }

        if (json.length() > 1) json += ",";
        json += "\"" + jsonEscape(name) + "\"";
    }
    return json + "]";
}

/** Serve new connections with it. Those on the old one keep it until they are done. */
void adopt(std::shared_ptr<TlsContext> fresh, bool own)
{
    current    = fresh;
    currentOwn = own;
    quietUntil = millis();
}

bool load()
{
    Preferences          store;
    std::vector<uint8_t> certificate, key;

    if (!openStore(store, true)) return false; // also when nothing was ever stored

    uint8_t slot     = store.isKey(KEY_SLOT) ? store.getUChar(KEY_SLOT, SLOT_NONE) : SLOT_NONE;
    bool    complete = slot != SLOT_NONE &&
                    readBlob(store, KEY_CERT[slot & SLOT_NUMBER], certificate) &&
                    readBlob(store, KEY_KEY[slot & SLOT_NUMBER], key);
    store.end();

    if (!complete) return false;

    int  rc    = 0;
    auto fresh = TlsContext::create(certificate, key, randomForTls, rc);
    knxsec::wipe(key.data(), key.size());

    if (!fresh)
    {
        sysLog.printf("TLS: stored certificate is not usable - %s\n", errorText(rc).c_str());
        return false;
    }
    adopt(fresh, (slot & SLOT_OWN) != 0);
    return true;
}

void removeSlot(Preferences& store, uint8_t number)
{
    if (store.isKey(KEY_KEY[number])) store.remove(KEY_KEY[number]);
    if (store.isKey(KEY_CERT[number])) store.remove(KEY_CERT[number]);
}

bool save(const std::vector<uint8_t>& certificate, const std::vector<uint8_t>& key, bool own)
{
    Preferences store;
    if (!openStore(store, false)) return false;

    uint8_t before = store.isKey(KEY_SLOT) ? store.getUChar(KEY_SLOT, SLOT_NONE) : SLOT_NONE;
    uint8_t number = (before != SLOT_NONE && (before & SLOT_NUMBER) == 0) ? 1 : 0;

    removeSlot(store, number); // what an interrupted attempt has left
    bool ok = store.putBytes(KEY_CERT[number], certificate.data(), certificate.size()) == certificate.size() &&
              store.putBytes(KEY_KEY[number], key.data(), key.size()) == key.size() &&
              store.putUChar(KEY_SLOT, number | (own ? SLOT_OWN : 0)) == 1;

    removeSlot(store, ok ? (number ^ 1) : number);
    store.end();
    return ok;
}

bool expiring()
{
    return current && TimeService::clockValid() &&
           toTime(current->certificate().valid_to) - time(nullptr) < (currentOwn ? WARN_SECONDS : RENEW_SECONDS);
}

/** An X.509 name as text, empty when it is longer than any sensible one. */
String nameText(const mbedtls_x509_name& name)
{
    char text[256];
    return mbedtls_x509_dn_gets(text, sizeof(text), &name) > 0 ? String(text) : String();
}
} // namespace

bool TlsCert::renew(String& error)
{
    uint32_t started = millis();
    String   name    = netManager.deviceName();
    String   host    = hostName();

    // An hour back, for a browser whose clock is slightly behind.
    time_t from = TimeService::clockValid() ? time(nullptr) - 3600 : buildDay();
    char   notBefore[15], notAfter[15];
    format(from, notBefore);
    format(from + VALID_SECONDS, notAfter);

    IPAddress address;
    uint8_t   octets[4] = {};
    bool      online    = address.fromString(netManager.currentIp()) && (uint32_t)address != 0;
    for (int i = 0; i < 4; i++) octets[i] = address[i];

    TlsSelfSigned what;
    what.commonName = host.c_str();
    what.dns[0]     = host.c_str();
    what.dns[1]     = name.c_str();
    what.ipv4       = online ? octets : nullptr;
    what.notBefore  = notBefore;
    what.notAfter   = notAfter;

    std::vector<uint8_t> certificate, key;
    int                  rc = tlsCreateSelfSigned(what, randomForTls, certificate, key);

    if (rc != 0)
    {
        error = errorText(rc);
        sysLog.printf("TLS: could not make a certificate - %s\n", error.c_str());
        return false;
    }

    auto fresh = TlsContext::create(certificate, key, randomForTls, rc);
    if (!fresh)
    {
        error = errorText(rc);
        sysLog.printf("TLS: new certificate is not usable - %s\n", error.c_str());
    }
    else
    {
        // In use even when it cannot be stored: better one that is gone after
        // the next start than none.
        if (!save(certificate, key, false))
            sysLog.println("TLS: WARNING - certificate not stored, it is gone after the next start");

        adopt(fresh, false);
        sysLog.printf("TLS: new certificate for %s in %lu ms\n", host.c_str(),
                      (unsigned long)(millis() - started));
        sysLog.printf("TLS: SHA-256 %s\n", fingerprint().c_str());
    }

    knxsec::wipe(key.data(), key.size());
    return (bool)fresh;
}

bool TlsCert::install(const char* text, size_t length, String& error)
{
    TlsImport   in;
    const char* problem = tlsImport(text, length, randomForTls, in);
    int         rc      = 0;
    std::shared_ptr<TlsContext> fresh;

    if (problem == nullptr)
    {
        fresh = TlsContext::create(in.chain, in.key, randomForTls, rc);
        if (!fresh) error = errorText(rc);
    }
    else
    {
        error = problem;
    }

    if (fresh && TimeService::clockValid())
    {
        time_t now = time(nullptr);
        if (toTime(fresh->certificate().valid_to) <= now)
            error = "the certificate has expired";
        else if (toTime(fresh->certificate().valid_from) > now)
            error = "the certificate is not valid yet, or the clock of the device is wrong";
    }

    // Stored first. One that is gone after the next start would be noticed
    // long after the upload has reported success.
    if (error.isEmpty() && !save(in.chain, in.key, true))
        error = "no room in the flash to store the certificate";

    knxsec::wipe(in.key.data(), in.key.size());

    if (!error.isEmpty())
    {
        sysLog.printf("TLS: uploaded certificate refused - %s\n", error.c_str());
        return false;
    }

    adopt(fresh, true);
    sysLog.printf("TLS: uploaded certificate in use, %u in the chain\n", (unsigned)in.certificates);
    sysLog.printf("TLS: SHA-256 %s\n", fingerprint().c_str());
    return true;
}

void TlsCert::begin()
{
    mbedtls_platform_set_calloc_free(allocate, heap_caps_free);

    if (!psramFound())
        sysLog.println("TLS: WARNING - no PSRAM, HTTPS is limited to two connections at a time");

    if (load())
        sysLog.printf("TLS: SHA-256 %s\n", fingerprint().c_str());
    else
        sysLog.println("TLS: no certificate yet, the first connection makes one");
}

std::shared_ptr<TlsContext> TlsCert::context()
{
    if (!current)
    {
        // Only once there is an address to put into it.
        if (!netManager.isApMode() && (int32_t)(millis() - quietUntil) >= 0)
        {
            String error;
            quietUntil = millis() + 10000; // should it fail, not for every connection
            renew(error);
        }
        return current;
    }

    if (expiring() && (int32_t)(millis() - quietUntil) >= 0)
    {
        if (currentOwn)
        {
            // Not replaced by one of our own: browsers would warn just the
            // same, and nobody would know why the name has changed.
            sysLog.println("TLS: WARNING - the uploaded certificate expires within a week or has expired");
            quietUntil = millis() + 86400UL * 1000;
        }
        else
        {
            String error;
            sysLog.println("TLS: certificate is about to expire");
            renew(error);
            quietUntil = millis() + 3600UL * 1000;
        }
    }
    return current;
}

String TlsCert::json()
{
    if (!current) return "{\"available\":false}";

    const mbedtls_x509_crt& crt   = current->certificate();
    const TlsStats&         stats = TlsTransport::stats();
    bool                    coversName;
    String                  names        = namesJson(crt, coversName);
    size_t                  certificates = 0;

    for (const mbedtls_x509_crt* c = &crt; c != nullptr; c = c->next) certificates++;

    String json = "{\"available\":true,\"uploaded\":" + String(currentOwn ? "true" : "false");
    json += ",\"subject\":\"" + jsonEscape(nameText(crt.subject)) + "\"";
    json += ",\"issuer\":\"" + jsonEscape(nameText(crt.issuer)) + "\"";
    json += ",\"certificates\":" + String((unsigned)certificates);
    json += ",\"names\":" + names;
    json += ",\"covers_name\":" + String(coversName ? "true" : "false");
    json += ",\"not_before\":" + String((unsigned long long)toTime(crt.valid_from));
    json += ",\"not_after\":" + String((unsigned long long)toTime(crt.valid_to));
    json += ",\"sha256\":\"" + fingerprint() + "\"";
    json += ",\"own_partition\":" + String(storePartition() ? "true" : "false");
    json += ",\"connections\":{\"active\":" + String(stats.active);
    json += ",\"peak\":" + String(stats.peak);
    json += ",\"max\":" + String((unsigned)maxConnections());
    json += ",\"full\":" + String(stats.full);
    json += ",\"resumed\":" + String(stats.resumed);
    json += ",\"failed\":" + String(stats.failed);
    json += ",\"rejected\":" + String(stats.rejected);
    json += ",\"max_full_ms\":" + String(stats.maxFullMs);
    json += ",\"max_resumed_ms\":" + String(stats.maxResumedMs);
    json += ",\"last_error\":\"" + (stats.lastError ? jsonEscape(errorText(stats.lastError)) : String()) + "\"";
    // Always asked from the task that does the handshakes.
    json += ",\"stack_free\":" + String((unsigned)uxTaskGetStackHighWaterMark(nullptr));
    json += "}}";
    return json;
}

String TlsCert::pem()
{
    String all;

    for (const mbedtls_x509_crt* c = current ? &current->certificate() : nullptr; c != nullptr; c = c->next)
    {
        std::vector<unsigned char> text(c->raw.len * 3 / 2 + 128);
        size_t                     written = 0;

        if (mbedtls_pem_write_buffer("-----BEGIN CERTIFICATE-----\n", "-----END CERTIFICATE-----\n",
                                     c->raw.p, c->raw.len, text.data(), text.size(), &written) != 0)
            return String();
        all += (const char*)text.data();
    }
    return all;
}

size_t TlsCert::maxConnections()
{
    // Browsers open up to six at once, and the next one as soon as they have
    // read an answer - before we have heard that the last one is closed.
    return psramFound() ? 12 : 2;
}

void TlsCert::eraseStore()
{
    // In the ordinary NVS it goes with everything else.
    if (storePartition() != nullptr) nvs_flash_erase_partition(PARTITION);
}
