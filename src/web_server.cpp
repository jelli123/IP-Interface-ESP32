/*
 *  web_server.cpp - Dashboard and REST API.
 */

#include <ESPAsyncWebServer.h>
#include <Update.h>
#include <WiFi.h>
#include <esp_heap_caps.h>
#include <sys/time.h>
#include <memory>
#include <new>
#include <utility>

#include "build_info.h"
#include "auth.h"
#include "bus_monitor.h"
#include "cpu_load.h"
#include "eth_interface.h"
#include "ets_access.h"
#include "knxip_shim.h"
#include "fw_hash.h"
#include "fw_signature.h"
#include "hour_meter.h"
#include "hw_config.h"
#include "interface_config.h"
#include "index_html.h"
#include "json_util.h"
#include "knx_identity.h"
#include "knx_link.h"
#include "knx_secure_crypto.h"
#include "lpc_isp.h"
#include "net_guard.h"
#include "net_manager.h"
#include "ota_service.h"
#include "sd_card.h"
#include "status_led.h"
#include "time_service.h"
#include "tls_cert.h"
#include "tls_transport.h"
#include "upload_gate.h"
#include "web_server.h"

#include "log_buffer.h"
/*
 * The dashboard and the API.
 *
 * Its own listener is never started: connections come from the two below,
 * which decide what may reach it. That keeps the decision in one place, and
 * ahead of the body handlers - those run before any middleware does.
 */
static AsyncWebServer server(443);

/** What a plain HTTP connection gets instead: the way to HTTPS. */
static AsyncWebServer redirector(80);

static AsyncServer httpPort(80);
static AsyncServer httpsPort(443);

/*
 * State of the running manual upload.
 *
 * Only ever touched from the async_tcp task, and only on behalf of the request
 * that g_upload has let in, so no locking is needed.
 */
static FwHash      g_uploadHash;
static FwSignature g_uploadSignature;
static String g_uploadSha256;
static bool   g_uploadHashFailed = false;
/* Reason the upload never got off the ground. Update.errorString() cannot
 * carry it: a refused begin() leaves the previous error in place. */
static String g_uploadError;

/* Set when the image was refused for its signature: "missing", "wrong" or
 * "revoked". The dashboard asks whether it should be installed all the same. */
static const char* g_uploadUnsigned = nullptr;

/** Update has been started by an upload and not been ended yet. */
static bool g_uploadWriting = false;

static void discardUpload()
{
    if (!g_uploadWriting) return;
    g_uploadWriting = false;
    Update.abort();
}

static UploadGate g_upload([]() {
    sysLog.println("OTA: upload abandoned");
    discardUpload();
});

/* Same for an LPC image: the body handler has to remember why it bailed out
 * so the response handler can say so. */
static String g_lpcUploadError;

/** The staging buffer belongs to an upload, not to a job of the programmer. */
static bool g_lpcUploading = false;

static void discardLpcUpload()
{
    if (!g_lpcUploading) return;
    g_lpcUploading = false;
    lpcIsp.uploadDiscard();
}

static UploadGate g_lpcUpload([]() {
    sysLog.println("LPC: upload abandoned");
    discardLpcUpload();
});

/* An uploaded certificate with its private key, one file after the other. In
 * PSRAM if there is any, and wiped as soon as it is no longer needed. */
static char*  g_certText = nullptr;
static size_t g_certLength = 0;
static String g_certError;

static void discardCertUpload()
{
    if (g_certText == nullptr) return;
    knxsec::wipe(g_certText, TlsCert::INSTALL_MAX + 1);
    heap_caps_free(g_certText);
    g_certText   = nullptr;
    g_certLength = 0;
}

static UploadGate g_certUpload(discardCertUpload);

/* ------------------------------------------------------------------------- *
 * Request gating
 * ------------------------------------------------------------------------- */

/** Reduce a URL or Host header to its bare host name, lower case. */
static String hostOnly(String value)
{
    int at = value.indexOf("://");
    if (at >= 0) value = value.substring(at + 3);

    at = value.indexOf('/');
    if (at >= 0) value = value.substring(0, at);

    if (value.startsWith("[")) // bracketed IPv6 literal, keep the brackets
    {
        at = value.indexOf(']');
        if (at >= 0) value = value.substring(0, at + 1);
    }
    else
    {
        at = value.indexOf(':');
        if (at >= 0) value = value.substring(0, at);
    }

    value.toLowerCase();
    return value;
}

/*
 * Cross-origin check. A malicious page open in a browser on the same LAN can
 * fire form POSTs at our endpoints - the victim's browser is the confused
 * deputy. Browsers attach an Origin header to every cross-origin POST, our own
 * UI is same-origin, and non-browser clients send none at all.
 *
 * No Origin -> allow. Origin host equals Host header -> allow. Anything else,
 * including the literal "null", is rejected.
 */
static bool originAllowed(AsyncWebServerRequest* request)
{
    if (!request->hasHeader("Origin"))
    {
        return true;
    }
    return hostOnly(request->header("Origin")) == hostOnly(request->host());
}

/*
 * Gate for every state changing endpoint. Sends its own 403.
 *
 * The provisioning access point is open - anyone in radio range can join it.
 * While it is up the web surface is restricted to onboarding, so the only
 * routes that pass are the ones marked allowInApMode.
 */
static bool mutationAllowed(AsyncWebServerRequest* request, bool allowInApMode = false)
{
    if (!originAllowed(request))
    {
        request->send(403, "application/json",
                      "{\"error\":\"cross-origin request rejected\"}");
        return false;
    }
    if (netManager.isApMode() && !allowInApMode)
    {
        request->send(403, "application/json",
                      "{\"error\":\"disabled while the provisioning AP is active\"}");
        return false;
    }
    return true;
}

/*
 * The same gate for handlers that take in a body, before they keep any of it.
 *
 * They run while the request is still arriving, ahead of the password check
 * and of mutationAllowed(). Those two answer the request afterwards, nothing
 * is sent from here.
 */
static bool bodyAllowed(AsyncWebServerRequest* request)
{
    return Auth::allowed(request) && originAllowed(request) && !netManager.isApMode();
}

/** Answer to an upload that UploadGate has not let in. */
static void uploadRefused(AsyncWebServerRequest* request)
{
    request->send(409, "application/json",
                  "{\"error\":\"no file, or another upload was in progress\"}");
}

/*
 * Printable ASCII, nothing else.
 *
 * The values guarded by this reach places that trust them: the TZ string goes
 * to setenv()/tzset(), the NTP server name to the resolver. Neither has a use
 * for a control character, and a CR or LF in a value that is also written to
 * the log would let a caller forge log lines around it.
 */
static bool printableAscii(const String& value, size_t max)
{
    if (value.length() == 0 || value.length() > max)
    {
        return false;
    }
    for (size_t i = 0; i < value.length(); i++)
    {
        char c = value[i];
        if (c < 0x20 || c > 0x7E) return false;
    }
    return true;
}

/** An upload file name as it may appear in the log: no control characters. */
static String logSafe(const String& value)
{
    String out;
    size_t n = (value.length() > 64) ? 64 : value.length();
    out.reserve(n);

    for (size_t i = 0; i < n; i++)
    {
        char c = value[i];
        out += (c < 0x20 || c > 0x7E) ? '?' : c;
    }
    return out;
}

/** Recording state, or why there is none. */
static String monitorStateName()
{
#ifndef SBIP_MONITOR_HOOK
    return String("no_hook");
#else
    if (!busMonitor.available()) return String("no_psram");

    static const char* NAMES[] = {"off", "armed", "running", "full"};
    return String(NAMES[busMonitor.state()]);
#endif
}

/* ------------------------------------------------------------------------- *
 * Status document
 * ------------------------------------------------------------------------- */

static String uptimeString()
{
    uint32_t seconds = millis() / 1000;
    char     buffer[48];
    snprintf(buffer, sizeof(buffer), "%lud %02dh %02dm %02ds",
             (unsigned long)(seconds / 86400),
             (int)((seconds % 86400) / 3600),
             (int)((seconds % 3600) / 60),
             (int)(seconds % 60));
    return String(buffer);
}

/** "0083:12345678" - the way ETS writes a serial number. SB-Project takes it as is. */
static String serialText(const uint8_t sn[6])
{
    char text[14];
    snprintf(text, sizeof(text), "%02X%02X:%02X%02X%02X%02X",
             sn[0], sn[1], sn[2], sn[3], sn[4], sn[5]);
    return String(text);
}

/*
 * The parts of the status document that are expensive to produce.
 *
 * The tunnel addresses come out of the KNX interface objects and the radio
 * level out of the WiFi driver; neither changes between two polls, but both
 * cost far more than the rest of the document put together. The dashboard
 * asks every two seconds, so they are refreshed on their own schedule.
 */
static String tunnelPaJson()
{
    static String   cached;
    static uint32_t cachedAt = 0;

    if (cached.length() && (uint32_t)(millis() - cachedAt) < 5000)
    {
        return cached;
    }

    uint16_t tunnelPa[KNX_TUNNELING];
    uint8_t  count = knxLink.tunnelAddresses(tunnelPa, KNX_TUNNELING);

    String json = "[";
    for (uint8_t i = 0; i < count; i++)
    {
        if (i) json += ",";
        json += "\"" + String((tunnelPa[i] >> 12) & 0x0F) + "." +
                String((tunnelPa[i] >> 8) & 0x0F) + "." +
                String(tunnelPa[i] & 0xFF) + "\"";
    }
    json += "]";

    cached   = json;
    cachedAt = millis();
    return cached;
}

static int32_t cachedRssi()
{
    static int32_t  cached   = 0;
    static uint32_t cachedAt = 0;

    if (netManager.isApMode() || netManager.isEthernetMode())
    {
        return 0;
    }
    if (cachedAt != 0 && (uint32_t)(millis() - cachedAt) < 5000)
    {
        return cached;
    }

    cached   = WiFi.RSSI();
    cachedAt = millis();
    return cached;
}

static String statusJson()
{
    const KnxLink::Stats& stats = knxLink.stats();

    String json = "{";
    json += "\"uptime\":\"" + uptimeString() + "\",";
    json += "\"hours_available\":" +
            String(hourMeter.available() ? "true" : "false") + ",";
    json += "\"hours\":" + String(hourMeter.hours()) + ",";
    json += "\"starts\":" + String(hourMeter.starts()) + ",";
    json += "\"device_name\":\"" + jsonEscape(netManager.deviceName()) + "\",";
    json += "\"knx_name\":\"" + jsonEscape(knxLink.friendlyName()) + "\",";
    json += "\"auth_user\":\"" + jsonEscape(Auth::user()) + "\",";
    json += "\"auth_possible\":" + String(Auth::recoveryPossible() ? "true" : "false") + ",";
    json += "\"iface\":\"" + String(netManager.activeInterface()) + "\",";
    json += "\"is_ap_mode\":" + String(netManager.isApMode() ? "true" : "false") + ",";
    json += "\"ssid\":\"" + jsonEscape(netManager.currentSsid()) + "\",";
    json += "\"ip\":\"" + netManager.currentIp() + "\",";
    json += "\"netmask\":\"" + netManager.currentNetmask() + "\",";
    json += "\"gateway\":\"" + netManager.currentGateway() + "\",";
    json += "\"dns\":\"" + netManager.currentDns() + "\",";
    json += "\"ip_from_ets\":" +
            String(netManager.addressFromEts() ? "true" : "false") + ",";
    json += "\"mac\":\"" + netManager.currentMac() + "\",";
    json += "\"wifi_connected\":" +
            String((netManager.isApMode() || netManager.isOnline()) ? "true" : "false") + ",";
    json += "\"rssi\":" + String(cachedRssi()) + ",";

    // Wired interface. Always reported so the dashboard can show that a
    // W5500 was looked for and not found.
    json += "\"eth\":{";
    json += "\"state\":\"" + String(ethInterface.stateName()) + "\",";
    json += "\"present\":" + String(ethInterface.chipPresent() ? "true" : "false") + ",";
    json += "\"active\":" + String(ethInterface.active() ? "true" : "false") + ",";
    json += "\"ip\":\"" + ethInterface.ipString() + "\",";
    json += "\"mac\":\"" + ethInterface.macString() + "\",";
    json += "\"speed\":" + String(ethInterface.linkSpeed()) + ",";
    json += "\"duplex\":\"" + String(ethInterface.fullDuplex() ? "full" : "half") + "\"";
    json += "},";

    json += "\"knx_configured\":" + String(knxLink.configured() ? "true" : "false") + ",";
    json += "\"knx_route_all\":" + String(knxLink.routeUnfiltered() ? "true" : "false") + ",";
    json += "\"knx_route_all_active\":" +
            String(knxLink.routeUnfilteredActive() ? "true" : "false") + ",";

    {
        uint8_t  allow = etsAccess.allowed();
        uint16_t last  = etsAccess.lastRefusedSource();
        uint32_t age   = etsAccess.lastRefusedAge();

        json += "\"ets_access\":{";
        json += "\"tp\":" + String((allow & EtsAccess::ALLOW_TP) ? "true" : "false") + ",";
        json += "\"tunnel\":" + String((allow & EtsAccess::ALLOW_TUNNEL) ? "true" : "false") + ",";
        json += "\"routing\":" + String((allow & EtsAccess::ALLOW_ROUTING) ? "true" : "false") + ",";
        json += "\"unlock_left\":" + String(etsAccess.unlockRemaining()) + ",";
        json += "\"refused\":" + String(etsAccess.refused());

        if (age != UINT32_MAX)
        {
            json += ",\"last_path\":\"" + String(EtsAccess::pathName(etsAccess.lastRefusedPath())) + "\"";
            json += ",\"last_source\":\"";
            if (last != 0)
            {
                json += String(last >> 12) + "." + String((last >> 8) & 0x0F) + "." + String(last & 0xFF);
            }
            json += "\",\"last_age\":" + String(age);
        }
        json += "},";
    }
    {
        const NetGuard::Refusals r = netGuard.refusals();

        json += "\"net_guard\":{";
        json += "\"enabled\":" + String(netGuard.enabled() ? "true" : "false") + ",";
        json += "\"refused\":" + String(r.count);
        if (r.count > 0)
        {
            json += ",\"last_ip\":\"" + NetGuard::text(r.ip) + "\"";
            json += ",\"last_service\":\"" + String(NetGuard::serviceName(r.service)) + "\"";
            json += ",\"last_age\":" + String(r.age);
        }
        json += "},";
    }
    json += "\"secure\":" + knxLink.secureJson() + ",";
    json += "\"led_present\":" + String(statusLed.present() ? "true" : "false") + ",";
    json += "\"led_beat_available\":" + String(statusLed.hasHeartbeat() ? "true" : "false") + ",";
    json += "\"led_heartbeat\":" + String(statusLed.heartbeat() ? "true" : "false") + ",";
    json += "\"led_brightness\":" + String(statusLed.brightness()) + ",";
    json += "\"wifi_enabled\":" + String(netManager.wifiEnabled() ? "true" : "false") + ",";
    json += "\"wifi_fallback\":" + String(netManager.wifiFallback() ? "true" : "false") + ",";
    json += "\"wifi_fallback_locked\":" +
            String(netManager.wifiCanBeDisabled() ? "false" : "true") + ",";
    json += "\"prog_mode\":" + String(knxLink.progMode() ? "true" : "false") + ",";

    uint16_t pa = knxLink.individualAddress();
    json += "\"knx_pa\":\"" + String((pa >> 12) & 0x0F) + "." +
            String((pa >> 8) & 0x0F) + "." + String(pa & 0xFF) + "\",";
    json += "\"knx_max_tunnels\":" + String(KNX_TUNNELING) + ",";

    /*
     * The first two octets are the manufacturer, so a knxprod from another
     * one changes the number - but only with the restart that activates it.
     * Until then the old one is what answers on the bus, and that is the one
     * shown; the coming one goes alongside so nobody types the wrong one into
     * ETS and waits for a device that cannot answer yet.
     */
    uint8_t sn[6];
    knxLink.serialNumber(sn);
    json += "\"knx_serial\":\"" + serialText(sn) + "\",";

    const uint16_t nextManufacturer = knxIdentity.stored().manufacturer;
    if (knxIdentity.rebootPending() &&
        nextManufacturer != (uint16_t)((sn[0] << 8) | sn[1]))
    {
        sn[0] = (uint8_t)(nextManufacturer >> 8);
        sn[1] = (uint8_t)(nextManufacturer & 0xFF);
        json += "\"knx_serial_next\":\"" + serialText(sn) + "\",";
    }

    // The addresses clients appear under when they talk through us. Worth
    // showing: they are what ETS assigns, and there is no other way to see
    // what actually ended up in the device.
    json += "\"knx_tunnel_pa\":" + tunnelPaJson() + ",";

    // The TP1 side. No NCN512x rail or crystal telemetry here: the Selfbus
    // SB-Interface emulates a plain TP-UART 2 and has no such registers.
    // What is on the UART is asked at startup and after every LPC job.
    json += "\"tp\":{";
    json += "\"type\":\"" + jsonEscape(lpcIsp.transceiverText()) + "\",";
    json += "\"transceiver\":" + lpcIsp.transceiverJson() + ",";
    json += "\"lpc_busy\":" + String(lpcIsp.busy() ? "true" : "false") + ",";
    json += "\"connected\":" + String(knxLink.tpConnected() ? "true" : "false") + ",";
    {
        // /LPC_READY: null when not wired or not driven by the emulator.
        int8_t ready = knxLink.lpcReady();
        json += "\"lpc_ready\":" + String(ready < 0 ? "null" : ready ? "true" : "false") + ",";
    }
    json += "\"baud\":" + String(SBIP_KNX_BAUDRATE) + ",";
    json += "\"rx_frames\":" + String(stats.tpRxFrames) + ",";
    json += "\"rx_ignored\":" + String(stats.tpRxIgnored) + ",";
    json += "\"rx_invalid\":" + String(stats.tpRxInvalid) + ",";
    json += "\"tx_frames\":" + String(stats.tpTxFrames) + ",";
    json += "\"tx_processed\":" + String(stats.tpTxProcessed) + ",";
    json += "\"con_ok\":" + String(stats.tpConOk) + ",";
    json += "\"con_failed\":" + String(stats.tpConFailed) + ",";
    json += "\"bus_load\":" + String(stats.busLoadPermille) + ",";
    json += "\"bus_load_peak\":" + String(stats.busLoadPeak) + ",";
    json += "\"bus_load_peak_age\":" + String(knxLink.busPeakAge()) + ",";
    json += "\"isp\":" + String(lpcIsp.available() ? "true" : "false") + ",";
    json += "\"self_test\":\"" + jsonEscape(String(knxLink.selfTestResult())) + "\"";
    json += "},";

    json += "\"ip_stats\":{";
    json += "\"rx_frames\":" + String(stats.ipRxFrames) + ",";
    json += "\"tx_frames\":" + String(stats.ipTxFrames);
    json += "},";

    json += "\"monitor\":\"" + monitorStateName() + "\",";
    json += "\"sd\":" + sdCard.statusJson() + ",";

    json += "\"build\":{";
    json += "\"version\":\"" FIRMWARE_VERSION "\",";
    json += "\"number\":" BUILD_NUMBER ",";
    json += "\"git\":\"" BUILD_GIT "\",";
    json += "\"partition\":\"" + String(OtaService::runningPartition()) + "\",";
    json += "\"ota_state\":\"" + String(OtaService::runningPartitionState()) + "\",";
    json += "\"partitions\":" + OtaService::partitionsJson();
    json += "},";

    json += "\"hardware\":{";
    json += "\"chip_model\":\"" + String(ESP.getChipModel()) + "\",";
    json += "\"chip_rev\":" + String(ESP.getChipRevision()) + ",";
    json += "\"cpu_freq\":" + String(ESP.getCpuFreqMHz()) + ",";
    json += "\"cpu_cores\":" + String(cpuLoad.cores()) + ",";

    json += "\"cpu_load\":[";
    for (uint8_t c = 0; c < cpuLoad.cores(); c++)
    {
        if (c) json += ",";
        json += String(cpuLoad.permille(c));
    }
    json += "],\"cpu_peak\":[";
    for (uint8_t c = 0; c < cpuLoad.cores(); c++)
    {
        if (c) json += ",";
        json += String(cpuLoad.peak(c));
    }
    json += "],";
    json += "\"loop_load\":" + String(cpuLoad.loopPermille()) + ",";
    json += "\"loop_peak\":" + String(cpuLoad.loopPeak()) + ",";
    json += "\"loop_max_us\":" + String(cpuLoad.loopMaxUs()) + ",";
    json += "\"peak_age\":" + String(cpuLoad.peakAge()) + ",";
    json += "\"heap_total\":" + String(ESP.getHeapSize()) + ",";
    json += "\"heap_free\":" + String(ESP.getFreeHeap()) + ",";
    json += "\"flash_size\":" + String(ESP.getFlashChipSize()) + ",";
    json += "\"sketch_size\":" + String(OtaService::sketchSize()) + ",";
    json += "\"part_size\":" + String(OtaService::partitionSize()) + ",";
    json += "\"psram_total\":" + String(ESP.getPsramSize()) + ",";
    json += "\"psram_free\":" + String(ESP.getFreePsram()) + ",";
    json += "\"log_size\":" + String(sysLog.capacity()) + ",";
    json += "\"log_used\":" + String(sysLog.used()) + ",";
    json += "\"log_psram\":" + String(sysLog.inPsram() ? "true" : "false") + ",";
    json += "\"log_rtc\":" + String(sysLog.keepAcrossReset() ? "true" : "false") + ",";
    json += "\"log_rtc_used\":" + String(sysLog.rtcUsed()) + ",";
    json += "\"profile_default\":" + String(hwConfig.usingDefaults() ? "true" : "false") + ",";
    json += "\"profile_fallback\":\"" + String(hwConfig.fallbackReason()) + "\",";
    json += "\"reboot_pending\":" + String(hwConfig.rebootPending() ? "true" : "false");
    json += "}";

    json += "}";
    return json;
}

/* ------------------------------------------------------------------------- *
 * Routes
 * ------------------------------------------------------------------------- */

static void registerCaptivePortalRoutes()
{
    // Probe URLs of the common operating systems. Redirecting them makes the
    // sign-in sheet pop up automatically once a phone joins the AP.
    auto redirectToRoot = [](AsyncWebServerRequest* request) {
        request->redirect(String("http://") + WiFi.softAPIP().toString() + "/");
    };

    server.on("/generate_204", HTTP_GET, redirectToRoot);
    server.on("/gen_204", HTTP_GET, redirectToRoot);
    server.on("/hotspot-detect.html", HTTP_GET, redirectToRoot);
    server.on("/canonical.html", HTTP_GET, redirectToRoot);
    server.on("/connecttest.txt", HTTP_GET, redirectToRoot);
    server.on("/ncsi.txt", HTTP_GET, redirectToRoot);

    server.onNotFound([](AsyncWebServerRequest* request) {
        if (netManager.isApMode())
        {
            request->redirect(String("http://") + WiFi.softAPIP().toString() + "/");
        }
        else
        {
            request->send(404, "text/plain", "Not found");
        }
    });
}

static void registerWifiRoutes()
{
    /*
     * Asynchronous scan. WiFi.scanNetworks(true) returns immediately and the
     * results are collected later. A blocking scan here would freeze the whole
     * async_tcp task - every HTTP and TCP callback - for several seconds.
     *
     * GET ?start=1 kicks off a fresh scan, a plain GET polls it.
     */
    server.on("/api/wifi/scan", HTTP_GET, [](AsyncWebServerRequest* request) {
        int n = WiFi.scanComplete();

        if (n == WIFI_SCAN_RUNNING)
        {
            request->send(200, "application/json", "{\"scanning\":true}");
            return;
        }
        if (request->hasParam("start") || n == WIFI_SCAN_FAILED)
        {
            WiFi.scanDelete();

            /*
             * The provisioning AP runs as WIFI_AP, without a station half -
             * that combination crashed the device on startup. scanNetworks()
             * does call WiFi.enableSTA(true) on its own, but the station then
             * comes up with modem sleep enabled, and a sleeping station finds
             * nothing. Switch deliberately and disable power save first.
             */
            if (WiFi.getMode() == WIFI_AP)
            {
                WiFi.mode(WIFI_AP_STA);
                WiFi.setSleep(WIFI_PS_NONE);
            }

            // A failed start used to be reported as "scanning", which left the
            // page polling forever instead of showing an error.
            if (WiFi.scanNetworks(true) == WIFI_SCAN_FAILED)
            {
                sysLog.println("WiFi: scan could not be started");
                request->send(500, "application/json",
                              "{\"error\":\"scan could not be started\"}");
                return;
            }

            request->send(200, "application/json", "{\"scanning\":true}");
            return;
        }

        String json = "[";
        for (int i = 0; i < n; i++)
        {
            if (i > 0) json += ",";
            json += "{\"ssid\":\"" + jsonEscape(WiFi.SSID(i)) + "\",";
            json += "\"rssi\":" + String(WiFi.RSSI(i)) + "}";
        }
        json += "]";

        WiFi.scanDelete();
        request->send(200, "application/json", json);
    });

    server.on("/api/wifi/connect", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request, true /* onboarding route */)) return;

        if (!request->hasParam("ssid", true))
        {
            request->send(400, "application/json", "{\"error\":\"missing ssid\"}");
            return;
        }

        String ssid = request->getParam("ssid", true)->value();
        String pass = request->hasParam("password", true)
                          ? request->getParam("password", true)->value()
                          : String("");

        ssid.trim();

        // An empty name would be stored and then rejected at boot, leaving the
        // device in the fallback AP with no hint why.
        if (ssid.length() == 0 || ssid.length() > 32)
        {
            request->send(400, "application/json",
                          "{\"error\":\"the network name must hold 1 to 32 characters\"}");
            return;
        }

        request->send(200, "application/json", "{\"status\":\"ok\"}");
        netManager.applyCredentials(ssid, pass);
    });

    server.on("/api/wifi/ap_mode", HTTP_POST, [](AsyncWebServerRequest* request) {
        // Locked in AP mode as well: pointless there, and in a fallback AP an
        // RF neighbour could otherwise wipe the stored credentials.
        if (!mutationAllowed(request)) return;

        request->send(200, "application/json", "{\"status\":\"ok\"}");
        netManager.forgetCredentials();
    });

    server.on("/api/wifi/fallback", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        bool enable = true;
        if (request->hasParam("enabled", true))
        {
            String value = request->getParam("enabled", true)->value();
            enable = (value == "1" || value == "true");
        }

        if (!enable && !netManager.wifiCanBeDisabled())
        {
            request->send(409, "application/json",
                          "{\"error\":\"no W5500 found - WiFi is the only way in\"}");
            return;
        }

        netManager.setWifiFallback(enable);
        request->send(200, "application/json",
                      String("{\"status\":\"ok\",\"enabled\":") +
                      (netManager.wifiFallback() ? "true" : "false") + "}");
    });

    server.on("/api/name", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("name", true))
        {
            request->send(400, "application/json", "{\"error\":\"missing name\"}");
            return;
        }

        if (!netManager.setDeviceName(request->getParam("name", true)->value()))
        {
            request->send(400, "application/json",
                          "{\"error\":\"1 to 31 characters from A-Z a-z 0-9 -, "
                          "not starting or ending with a hyphen\"}");
            return;
        }

        request->send(200, "application/json",
                      "{\"status\":\"ok\",\"reboot_required\":true}");
    });
}

static void registerKnxRoutes()
{
    // Accepts ?state=on|off|toggle, default toggle. Returns the requested
    // state; the UI re-syncs to the real one via /api/status.
    server.on("/api/progmode", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        String state = "toggle";
        if (request->hasParam("state", true))
        {
            state = request->getParam("state", true)->value();
        }
        else if (request->hasParam("state"))
        {
            state = request->getParam("state")->value();
        }

        bool newState;
        if (state == "on")       newState = true;
        else if (state == "off") newState = false;
        else                     newState = !knxLink.progMode();

        // Never touch the KNX stack from the async_tcp task - that races
        // knx.loop(). requestProgMode() defers the write to the main task.
        knxLink.requestProgMode(newState);

        request->send(200, "application/json",
                      String("{\"prog_mode\":") + (newState ? "true" : "false") + "}");
    });

    /*
     * Factory reset of the KNX side only.
     *
     * Needed because the stack derives the tunnel addresses from the device
     * address exactly once and then keeps them. Programming the device later
     * leaves its tunnels behind in the old line, and ETS refuses to download
     * with "more than one device in programming mode".
     *
     * WiFi credentials and the hardware profile are in separate NVS
     * namespaces and survive.
     */
    server.on("/api/knx/reset", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!knxLink.resetConfiguration())
        {
            request->send(500, "application/json",
                          "{\"error\":\"could not clear the KNX configuration\"}");
            return;
        }

        request->send(200, "application/json",
                      "{\"status\":\"ok\",\"reboot\":true}");

        // The stack keeps its tables in RAM, so only a restart makes the wipe
        // effective.
        netManager.scheduleReboot();
    });

    /*
     * Forward group telegrams without a downloaded filter table. Takes effect
     * immediately, no restart needed - the flag is read per telegram.
     */
    server.on("/api/knx/routing", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("unfiltered", true))
        {
            request->send(400, "application/json",
                          "{\"error\":\"parameter 'unfiltered' missing\"}");
            return;
        }

        bool enable = request->getParam("unfiltered", true)->value() == "1";
        knxLink.routeUnfiltered(enable);
        sysLog.printf("KNX: unfiltered routing %s\n", enable ? "on" : "off");

        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });

    /*
     * Which path may manage the device: tp, tunnel and routing, each 0 or 1.
     * Takes effect with the next frame. Deliberately only here and on the
     * buttons - never over KNX, see ets_access.h.
     */
    server.on("/api/knx/ets_access", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        static const char* const NAMES[] = {"tp", "tunnel", "routing"};
        static const uint8_t     BITS[]  = {EtsAccess::ALLOW_TP, EtsAccess::ALLOW_TUNNEL,
                                            EtsAccess::ALLOW_ROUTING};
        uint8_t mask = 0;

        for (uint8_t i = 0; i < 3; i++)
        {
            if (!request->hasParam(NAMES[i], true))
            {
                request->send(400, "application/json",
                              String("{\"error\":\"parameter '") + NAMES[i] + "' missing\"}");
                return;
            }
            if (request->getParam(NAMES[i], true)->value() == "1") mask |= BITS[i];
        }

        etsAccess.setAllowed(mask);
        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });

    // Accepts state=on|off: open every path for a while, or end that early.
    server.on("/api/knx/ets_unlock", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        bool enable = !request->hasParam("state", true) ||
                      request->getParam("state", true)->value() != "off";
        etsAccess.unlock(enable);

        request->send(200, "application/json",
                      String("{\"unlock_left\":") + etsAccess.unlockRemaining() + "}");
    });

    /*
     * The device certificate for ETS: serial number and FDSK. Only on
     * request, never in the status poll - it is the tool key of a device in
     * delivery state.
     */
    server.on("/api/knx/secure/certificate", HTTP_GET, [](AsyncWebServerRequest* request) {
        String json = knxLink.certificateJson();
        if (json.length() == 0)
        {
            request->send(409, "application/json",
                          "{\"error\":\"the FDSK is inactive - ETS has set its own tool key\"}");
            return;
        }
        request->send(200, "application/json", json);
    });

    /*
     * Back to KNX Secure delivery state without touching the rest of the ETS
     * configuration: tool key = FDSK, no security object, no KNXnet/IP Secure
     * keys. The way out when the ETS project with the keys is lost.
     */
    /*
     * KNXnet/IP over TCP on or off (tcp=1|0). Stored, effective after a
     * restart: the listener and the core version in every discovery answer
     * change together, and ETS remembers what it found.
     */
    server.on("/api/knx/tcp", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("tcp", true))
        {
            request->send(400, "application/json", "{\"error\":\"parameter 'tcp' missing\"}");
            return;
        }

        knxIpShim.tcpEnabled(request->getParam("tcp", true)->value() == "1");
        request->send(200, "application/json", "{\"status\":\"ok\",\"restart\":true}");
    });

    server.on("/api/knx/secure/reset", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        knxLink.requestSecureReset();
        request->send(200, "application/json", "{\"status\":\"ok\",\"reboot\":true}");
        netManager.scheduleReboot();
    });

    /* --------------------------------------------------------------------- *
     * Device identity
     *
     * What ETS matches against its product database. Only ever read at
     * startup, so every change here needs a restart - the endpoint says so
     * rather than pretending otherwise.
     * --------------------------------------------------------------------- */

    server.on(AsyncURIMatcher::exact("/api/knx/identity"), HTTP_GET,
              [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", knxIdentity.toJson());
    });

    /*
     * The interface objects of the running stack. Read by the dashboard to
     * check the load procedure of a knxprod against what is there to write
     * to, see KnxLink::objectsJson().
     */
    server.on("/api/knx/objects", HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", knxLink.objectsJson());
    });

    /*
     * Replace the stored identity. Body is the raw JSON document, the same
     * one /api/knx/identity hands out under "active", so a file saved from
     * one device can be loaded into the next.
     *
     * Small on purpose: nine fields, none of them a list.
     */
    static const size_t IDENTITY_MAX_BODY = 1024;

    // Exact, or this would also answer POST /api/knx/identity/reset - the
    // first matching handler wins and the default matcher accepts any
    // sub-path.
    server.on(
        AsyncURIMatcher::exact("/api/knx/identity"), HTTP_POST,
        [](AsyncWebServerRequest* request) {
            // Every reply is written here; the body handler below only
            // collects, exactly as /api/hwconfig does.
            if (!mutationAllowed(request)) return;

            if (request->contentLength() > IDENTITY_MAX_BODY)
            {
                request->send(413, "application/json", "{\"error\":\"body too large\"}");
                return;
            }

            String* body = (String*)request->_tempObject;
            if (body == nullptr || body->length() == 0)
            {
                delete body;
                request->_tempObject = nullptr;
                request->send(400, "application/json", "{\"error\":\"empty body\"}");
                return;
            }

            /*
             * What the stack will do with its flash image on the next start
             * decides whether the address has to be parked: it discards the
             * whole image when manufacturer, hardware type or version no
             * longer match it, and the individual address goes with it.
             */
            KnxIdentity before = knxIdentity.active();

            String error;
            bool   ok = knxIdentity.applyJson(*body, error);

            // The request destructor frees _tempObject with free(), which
            // would leave the String's own buffer behind.
            delete body;
            request->_tempObject = nullptr;

            if (!ok)
            {
                request->send(400, "application/json",
                              String("{\"error\":\"") + jsonEscape(error) + "\"}");
                return;
            }

            /*
             * Only now, on the stored result: the document is a patch, so
             * what it means for the image cannot be read off the request.
             * Storing the identity does not touch the running stack, so the
             * address is still there to be read.
             */
            bool invalidates = KnxIdentityStore::invalidatesImage(before, knxIdentity.stored());
            if (invalidates) knxLink.preserveAddress();

            sysLog.printf("KNX: identity stored - manufacturer 0x%04X, "
                          "application 0x%04X v%u%s\n",
                          (unsigned)knxIdentity.stored().manufacturer,
                          (unsigned)knxIdentity.stored().appNumber,
                          (unsigned)knxIdentity.stored().appVersion,
                          invalidates ? ", the ETS download becomes invalid" : "");

            request->send(200, "application/json",
                          String("{\"status\":\"ok\",\"reboot_required\":") +
                              (knxIdentity.rebootPending() ? "true" : "false") +
                              ",\"erases_download\":" +
                              (invalidates ? "true" : "false") + "}");
        },
        nullptr,
        [](AsyncWebServerRequest* request, uint8_t* data, size_t len,
           size_t index, size_t total) {
            // Collect only. Gate here as well so a rejected request never
            // has a buffer allocated for it.
            if (!bodyAllowed(request)) return;
            if (total > IDENTITY_MAX_BODY) return;

            if (index == 0)
            {
                request->_tempObject = new String();
                ((String*)request->_tempObject)->reserve(total + 1);
            }

            String* body = (String*)request->_tempObject;
            if (body == nullptr) return;

            // total is what the client announced. A chunked request announces
            // nothing, so the accumulated length is the one that has to hold.
            if (body->length() + len > IDENTITY_MAX_BODY)
            {
                body->clear();
                return;
            }

            for (size_t i = 0; i < len; i++)
            {
                *body += (char)data[i];
            }
        });

    server.on("/api/knx/identity/reset", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        bool invalidates = KnxIdentityStore::invalidatesImage(
            knxIdentity.active(), KnxIdentityStore::defaults());

        if (!knxIdentity.resetToDefaults())
        {
            request->send(500, "application/json",
                          "{\"error\":\"the stored identity could not be cleared\"}");
            return;
        }

        if (invalidates) knxLink.preserveAddress();

        request->send(200, "application/json",
                      String("{\"status\":\"ok\",\"reboot_required\":") +
                          (knxIdentity.rebootPending() ? "true" : "false") +
                          ",\"erases_download\":" + (invalidates ? "true" : "false") + "}");
    });

    /*
     * The group addresses the filter table lets through. Capped because the
     * response is built in RAM and a full table can hold thousands.
     */
    server.on("/api/knx/filter", HTTP_GET, [](AsyncWebServerRequest* request) {
        static const uint16_t LIMIT = 400;

        uint16_t* addresses = new (std::nothrow) uint16_t[LIMIT];

        if (addresses == nullptr)
        {
            request->send(500, "application/json", "{\"error\":\"out of memory\"}");
            return;
        }

        uint16_t total  = 0;
        bool     loaded = knxLink.filterTable(addresses, LIMIT, total);
        uint16_t shown  = (total < LIMIT) ? total : LIMIT;

        String json = "{\"loaded\":";
        json += loaded ? "true" : "false";
        json += ",\"total\":" + String(total);
        json += ",\"addresses\":[";

        for (uint16_t i = 0; i < shown; i++)
        {
            if (i) json += ",";
            json += "\"" + String((addresses[i] >> 11) & 0x1F) + "/" +
                    String((addresses[i] >> 8) & 0x07) + "/" +
                    String(addresses[i] & 0xFF) + "\"";
        }

        json += "]}";
        delete[] addresses;

        request->send(200, "application/json", json);
    });
}

/* ------------------------------------------------------------------------- *
 * Time server
 * ------------------------------------------------------------------------- */

/** Parse a group address given either as "1/2/3" or as a plain number. */
static uint16_t parseGroupAddress(const String& text)
{
    String value = text;
    value.trim();
    if (value.length() == 0)
    {
        return 0;
    }

    int firstSlash = value.indexOf('/');
    if (firstSlash < 0)
    {
        return (uint16_t)value.toInt();
    }

    int secondSlash = value.indexOf('/', firstSlash + 1);
    if (secondSlash < 0)
    {
        // two level notation: main/sub
        uint16_t main = (uint16_t)value.substring(0, firstSlash).toInt();
        uint16_t sub  = (uint16_t)value.substring(firstSlash + 1).toInt();
        return (uint16_t)(((main & 0x1F) << 11) | (sub & 0x07FF));
    }

    uint16_t main   = (uint16_t)value.substring(0, firstSlash).toInt();
    uint16_t middle = (uint16_t)value.substring(firstSlash + 1, secondSlash).toInt();
    uint16_t sub    = (uint16_t)value.substring(secondSlash + 1).toInt();
    return (uint16_t)(((main & 0x1F) << 11) | ((middle & 0x07) << 8) | (sub & 0xFF));
}

/** Render a group address as "1/2/3", or an empty string for 0. */
static String formatGroupAddress(uint16_t address)
{
    if (address == 0)
    {
        return String("");
    }
    return String((address >> 11) & 0x1F) + "/" +
           String((address >> 8) & 0x07) + "/" +
           String(address & 0xFF);
}

static String timeJson()
{
    const TimeService::Config& config = timeService.config();

    String json = "{";
    json += "\"enabled\":" + String(config.enabled ? "true" : "false") + ",";
    json += "\"ga_datetime\":\"" + formatGroupAddress(config.gaDateTime) + "\",";
    json += "\"ga_time\":\"" + formatGroupAddress(config.gaTime) + "\",";
    json += "\"ga_date\":\"" + formatGroupAddress(config.gaDate) + "\",";
    json += "\"interval_min\":" + String(config.intervalMin) + ",";
    json += "\"ntp_enabled\":" + String(config.ntpEnabled ? "true" : "false") + ",";
    json += "\"ntp_from_dhcp\":" + String(config.ntpFromDhcp ? "true" : "false") + ",";
    json += "\"ntp_dhcp_active\":" + String(timeService.ntpFromDhcpActive() ? "true" : "false") + ",";
    json += "\"ntp_server\":\"" + jsonEscape(String(config.ntpServer)) + "\",";
    json += "\"ntp_active\":\"" + jsonEscape(timeService.activeNtpServer()) + "\",";
    json += "\"tz\":\"" + jsonEscape(String(config.tz)) + "\",";
    json += "\"source\":\"" + String(timeService.sourceName()) + "\",";
    json += "\"since_sync_s\":" + String(timeService.secondsSinceSync()) + ",";
    json += "\"rtc_present\":" + String(timeService.rtcPresent() ? "true" : "false") + ",";
    json += "\"storage_mode\":" + String(timeService.storageMode() ? "true" : "false") + ",";
    json += "\"clock_valid\":" + String(TimeService::clockValid() ? "true" : "false") + ",";
    json += "\"local_time\":\"" + timeService.localTimeString() + "\",";
    json += "\"next_send_s\":" + String(timeService.secondsToNextSend());
    json += "}";
    return json;
}

static void registerTimeRoutes()
{
    server.on("/api/time", HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", timeJson());
    });

    // Full configuration write. Missing fields keep their current value so the
    // UI can send partial forms.
    server.on("/api/time/config", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        TimeService::Config config = timeService.config();

        auto param = [request](const char* name, String& out) -> bool {
            if (request->hasParam(name, true))
            {
                out = request->getParam(name, true)->value();
                return true;
            }
            return false;
        };

        String value;
        if (param("enabled", value))      config.enabled = (value == "1" || value == "true");
        if (param("ga_datetime", value))  config.gaDateTime = parseGroupAddress(value);
        if (param("ga_time", value))      config.gaTime = parseGroupAddress(value);
        if (param("ga_date", value))      config.gaDate = parseGroupAddress(value);
        if (param("ntp_enabled", value))  config.ntpEnabled = (value == "1" || value == "true");
        if (param("ntp_from_dhcp", value)) config.ntpFromDhcp = (value == "1" || value == "true");

        if (param("interval_min", value))
        {
            long minutes = value.toInt();
            if (minutes < 1)     minutes = 1;
            if (minutes > 10080) minutes = 10080; // a week
            config.intervalMin = (uint16_t)minutes;
        }

        if (param("ntp_server", value))
        {
            if (!printableAscii(value, sizeof(config.ntpServer) - 1))
            {
                request->send(400, "application/json", "{\"error\":\"bad ntp_server\"}");
                return;
            }
            strlcpy(config.ntpServer, value.c_str(), sizeof(config.ntpServer));
        }

        if (param("tz", value))
        {
            if (!printableAscii(value, sizeof(config.tz) - 1))
            {
                request->send(400, "application/json", "{\"error\":\"bad tz\"}");
                return;
            }
            strlcpy(config.tz, value.c_str(), sizeof(config.tz));
        }

        timeService.applyConfig(config);
        request->send(200, "application/json", timeJson());
    });

    // Set the clock. "epoch" carries UTC seconds - the browser sends
    // Date.now()/1000, a manual entry is converted client side.
    server.on("/api/time/set", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("epoch", true))
        {
            request->send(400, "application/json", "{\"error\":\"missing epoch\"}");
            return;
        }

        uint32_t epoch = (uint32_t)strtoul(request->getParam("epoch", true)->value().c_str(),
                                           nullptr, 10);
        if (!timeService.requestSetUtc(epoch))
        {
            request->send(400, "application/json", "{\"error\":\"implausible timestamp\"}");
            return;
        }

        request->send(202, "application/json", "{\"status\":\"ok\"}");
    });

    // Storage mode of the RTC, see TimeService::requestStorageMode().
    server.on("/api/time/storage", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("enabled", true))
        {
            request->send(400, "application/json", "{\"error\":\"missing enabled\"}");
            return;
        }

        const String value = request->getParam("enabled", true)->value();
        if (!timeService.requestStorageMode(value == "1" || value == "true"))
        {
            request->send(409, "application/json", "{\"error\":\"no RTC\"}");
            return;
        }

        request->send(202, "application/json", "{\"status\":\"ok\"}");
    });

    // Send the configured telegrams immediately.
    server.on("/api/time/send", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!TimeService::clockValid())
        {
            request->send(409, "application/json", "{\"error\":\"clock not set\"}");
            return;
        }

        timeService.requestSend();
        request->send(202, "application/json", "{\"status\":\"ok\"}");
    });
}

/* ------------------------------------------------------------------------- *
 * Hardware profile
 * ------------------------------------------------------------------------- */

static void registerHardwareRoutes()
{
    server.on("/api/hwconfig", HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", hwConfig.toJson());
    });

    /*
     * Replace the stored profile. Body is the raw JSON document, not a form
     * field, so the same file can be uploaded that /api/hwconfig hands out.
     *
     * Applied on the next boot only - pins cannot be moved while the
     * peripherals using them are running.
     */
    static const size_t HWCONFIG_MAX_BODY = 6144;

    // Exact, or this would also answer POST /api/hwconfig/reset - the first
    // matching handler wins and the default matcher accepts any sub-path.
    server.on(
        AsyncURIMatcher::exact("/api/hwconfig"), HTTP_POST,
        [](AsyncWebServerRequest* request) {
            // Every reply is written here. The body handler below runs first
            // and must stay silent: whatever it sent would be replaced by the
            // response from this handler, which runs unconditionally once the
            // request is complete.
            if (!mutationAllowed(request)) return;

            if (request->contentLength() > HWCONFIG_MAX_BODY)
            {
                request->send(413, "application/json", "{\"error\":\"body too large\"}");
                return;
            }

            String* body = (String*)request->_tempObject;
            if (body == nullptr || body->length() == 0)
            {
                // Also covers a body the collector dropped for exceeding the
                // cap, which would otherwise look like an empty patch and
                // store the running profile again.
                delete body;
                request->_tempObject = nullptr;
                request->send(400, "application/json", "{\"error\":\"empty body\"}");
                return;
            }

            String error;
            bool   ok = hwConfig.applyJson(*body, error);

            // The request destructor frees _tempObject with free(), which
            // would leave the String's own buffer behind.
            delete body;
            request->_tempObject = nullptr;

            if (!ok)
            {
                request->send(400, "application/json",
                              String("{\"error\":\"") + jsonEscape(error) + "\"}");
                return;
            }

            request->send(200, "application/json",
                          String("{\"status\":\"ok\",\"reboot_required\":") +
                              (hwConfig.rebootPending() ? "true" : "false") + "}");
        },
        nullptr,
        [](AsyncWebServerRequest* request, uint8_t* data, size_t len,
           size_t index, size_t total) {
            // Collect only. Gate here as well so a rejected request never has
            // a buffer allocated for it.
            if (!bodyAllowed(request)) return;
            if (total > HWCONFIG_MAX_BODY) return;

            if (index == 0)
            {
                request->_tempObject = new String();
                ((String*)request->_tempObject)->reserve(total + 1);
            }

            String* body = (String*)request->_tempObject;
            if (body == nullptr) return;

            // total is what the client announced. A chunked request announces
            // nothing, so the cap above can be passed with a Content-Length
            // of zero - the accumulated length is the one that has to hold.
            if (body->length() + len > HWCONFIG_MAX_BODY)
            {
                body->clear();
                return;
            }

            for (size_t i = 0; i < len; i++)
            {
                *body += (char)data[i];
            }
        });

    server.on("/api/hwconfig/reset", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!hwConfig.resetToDefaults())
        {
            request->send(500, "application/json",
                          "{\"error\":\"the stored profile could not be cleared\"}");
            return;
        }

        request->send(200, "application/json",
                      "{\"status\":\"ok\",\"reboot_required\":true}");
    });

    /*
     * Factory reset: the whole NVS partition, not just the profile.
     *
     * Without this the only way out of a bad configuration was a button
     * assigned to HW_BTNF_FACTORY - and the defaults deliberately carry none,
     * so a device whose profile no longer matches its wiring had to be erased
     * over USB. That is a poor answer for something reachable over the
     * network.
     *
     * Erases everything: hardware profile, WiFi credentials, KNX
     * configuration, operating hours, passwords.
     */
    server.on("/api/factory", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        sysLog.println("Factory reset requested over the API");
        request->send(200, "application/json",
                      "{\"status\":\"ok\",\"reboot\":true}");
        netManager.scheduleFactoryReset();
    });

    /*
     * Accepts ?scope=bus|cpu|all, default all. A peak only says something
     * next to the period it covers, so every bar carries its own age on the
     * dashboard - which is what lets the two be cleared apart.
     */
    server.on("/api/peaks/reset", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        String scope = "all";
        if (request->hasParam("scope", true))
        {
            scope = request->getParam("scope", true)->value();
        }
        else if (request->hasParam("scope"))
        {
            scope = request->getParam("scope")->value();
        }

        if (scope != "cpu") knxLink.resetPeak();
        if (scope != "bus") cpuLoad.resetPeaks();

        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });

    server.on("/api/reboot", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;
        request->send(200, "application/json", "{\"status\":\"ok\"}");
        netManager.scheduleReboot();
    });

    server.on("/api/hours/reset", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;
        hourMeter.reset();
        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });
}

static void registerOtaRoutes()
{
    /*
     * Manual firmware upload, multipart field "firmware".
     *
     * An optional X-SHA256 header (64 hex chars) is verified before the boot
     * partition is switched, so a corrupt or truncated upload cannot brick the
     * device. X-MD5 is still accepted for tooling that only produces MD5, but
     * SHA-256 takes precedence when both are present.
     *
     * An image that scripts/release.py has not signed, or not with a key that
     * is good here (include/firmware_keys.h), is refused with 422.
     * "X-Allow-Unsigned: 1" takes it nevertheless, for a build of one's own:
     * whoever may upload here could use the USB port too.
     */
    // Exact: without it this handler also takes POST /api/ota/switch, and a
    // request meant to change the boot slot is answered with "upload
    // accepted" instead - the upload path then reboots without switching.
    server.on(
        AsyncURIMatcher::exact("/api/ota"), HTTP_POST,
        [](AsyncWebServerRequest* request) {
            // Gate again: the body handler already refused to start Update
            // for a rejected request, so without this we would answer with a
            // cheerful 200.
            if (!mutationAllowed(request)) return;
            if (!g_upload.holds(request))
            {
                uploadRefused(request);
                return;
            }
            g_upload.close();

            // The last block ends the update. Still going means that it never
            // came, as in a body cut off by a wrong Content-Length.
            if (g_uploadWriting)
            {
                discardUpload();
                if (g_uploadError.isEmpty()) g_uploadError = "the upload is incomplete";
            }

            bool ok = g_uploadError.isEmpty() && !g_uploadHashFailed &&
                      !Update.hasError();

            String reason = g_uploadHashFailed ? String("sha256 mismatch")
                            : !g_uploadError.isEmpty() ? g_uploadError
                                                       : String(Update.errorString());

            String body = ok ? String("{\"status\":\"ok\"}")
                             : String("{\"error\":\"") + reason + "\"";
            int    code = ok ? 200 : 500;

            if (!ok && g_uploadUnsigned != nullptr)
            {
                body += String(",\"signature\":\"") + g_uploadUnsigned + "\"";
                code = 422;
            }
            if (!ok) body += "}";

            AsyncWebServerResponse* response =
                request->beginResponse(code, "application/json", body);
            response->addHeader("Connection", "close");
            request->send(response);

            if (ok)
            {
                sysLog.println("OTA: upload accepted, rebooting shortly");
                netManager.scheduleReboot();
            }
        },
        [](AsyncWebServerRequest* request, String filename, size_t index,
           uint8_t* data, size_t len, bool final) {
            if (index == 0)
            {
                // Before anything is touched: an upload that is refused must
                // not reset the checksum of the one that is running.
                if (!bodyAllowed(request) || !g_upload.open(request))
                {
                    sysLog.println("OTA: upload refused");
                    return;
                }

                g_uploadSha256 = "";
                g_uploadHashFailed = false;
                g_uploadError = "";
                g_uploadUnsigned = nullptr;

                sysLog.printf("OTA: upload start: %s\n", logSafe(filename).c_str());

                // Not one of ours, those end with their request.
                if (Update.isRunning())
                {
                    g_uploadError = "an online update is running";
                    return;
                }

                if (!Update.begin(UPDATE_SIZE_UNKNOWN))
                {
                    g_uploadError = Update.errorString();
                    Update.printError(Serial);
                    return;
                }
                g_uploadWriting = true;
                g_uploadSignature.begin();

                sysLog.printf("OTA: target partition holds %u bytes\n",
                              (unsigned)Update.size());

                if (request->hasHeader("X-SHA256"))
                {
                    String sha = request->header("X-SHA256");
                    if (FwHash::isValidHex(sha))
                    {
                        g_uploadSha256 = sha;
                        g_uploadHash.begin();
                        sysLog.printf("OTA: SHA-256 target %s\n", sha.c_str());
                    }
                    else
                    {
                        sysLog.println("OTA: X-SHA256 ignored (bad format)");
                    }
                }
                else if (request->hasHeader("X-MD5"))
                {
                    // Legacy path. MD5 is no longer collision resistant, so it
                    // only guards against transport corruption here - which is
                    // all Update.h ever used it for.
                    String md5 = request->header("X-MD5");
                    md5.trim();
                    md5.toLowerCase();
                    if (md5.length() == 32 && Update.setMD5(md5.c_str()))
                    {
                        sysLog.printf("OTA: MD5 target %s (legacy)\n", md5.c_str());
                    }
                    else
                    {
                        sysLog.println("OTA: X-MD5 ignored (bad format)");
                    }
                }
                else
                {
                    sysLog.println("OTA: no checksum header - proceeding unverified");
                }
            }

            // Blocks of a request that was refused end here.
            if (!g_upload.holds(request) || !g_uploadWriting) return;

            if (len && Update.isRunning() && !Update.hasError())
            {
                // Update.begin(UPDATE_SIZE_UNKNOWN) set the limit to the OTA
                // partition size. Compare against what Update itself has left
                // rather than against the upload offset - the two drift apart
                // because progress() only counts flushed sectors.
                if (len > Update.remaining())
                {
                    sysLog.printf("OTA: image exceeds the %u byte partition - abort\n",
                                  (unsigned)Update.size());
                    g_uploadError = "image larger than the OTA partition";
                    discardUpload();
                }
                else if (Update.write(data, len) != len)
                {
                    Update.printError(Serial);
                    g_uploadError = Update.errorString();
                    discardUpload();
                }
                else
                {
                    g_uploadSignature.update(data, len);
                    if (g_uploadSha256.length() > 0) g_uploadHash.update(data, len);
                }
            }

            if (final && Update.isRunning())
            {
                g_uploadWriting = false;

                // Verify before end(): only that call switches the boot
                // partition, so a mismatch here is completely harmless.
                if (g_uploadSha256.length() > 0)
                {
                    g_uploadHash.finish();
                    if (!g_uploadHash.matches(g_uploadSha256))
                    {
                        sysLog.printf("OTA: SHA-256 mismatch\n  expected %s\n  actual   %s\n",
                                      g_uploadSha256.c_str(), g_uploadHash.hex().c_str());
                        g_uploadHashFailed = true;
                        Update.abort();
                        return;
                    }
                    sysLog.println("OTA: SHA-256 ok");
                }

                FwSignature::Result signature = g_uploadSignature.finish();
                if (signature != FwSignature::VALID)
                {
                    bool missing = signature == FwSignature::MISSING;
                    bool revoked = signature == FwSignature::REVOKED;

                    if (request->header("X-Allow-Unsigned") != "1")
                    {
                        g_uploadUnsigned = missing   ? "missing"
                                           : revoked ? "revoked"
                                                     : "wrong";
                        g_uploadError = missing   ? String("the image is not signed")
                                        : revoked ? "signed with the revoked key '" +
                                                        g_uploadSignature.signer() + "'"
                                                  : String("the signature does not fit");
                        sysLog.println("OTA: " + g_uploadError + " - refused");
                        Update.abort();
                        return;
                    }
                    sysLog.printf("OTA: %s signature, taken on request\n",
                                  missing ? "no" : revoked ? "revoked" : "wrong");
                }

                if (!Update.end(true))
                {
                    Update.printError(Serial);
                }
                else
                {
                    sysLog.printf("OTA: %u bytes written\n", (unsigned)(index + len));
                }
            }
        });

    server.on("/api/update/check", HTTP_GET, [](AsyncWebServerRequest* request) {
        otaService.startCheck();
        request->send(200, "application/json", otaService.statusJson());
    });

    server.on("/api/update/install", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;
        bool ok = otaService.startInstall();
        request->send(ok ? 202 : 409, "application/json", otaService.statusJson());
    });

    server.on("/api/update/status", HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", otaService.statusJson());
    });

    /*
     * Boot from the other slot next time. Not an upload target choice - an
     * upload always lands in the slot that is not executing.
     */
    server.on("/api/ota/switch", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        String error;

        if (!OtaService::switchPartition(error))
        {
            request->send(409, "application/json",
                          "{\"error\":\"" + jsonEscape(error) + "\"}");
            return;
        }

        request->send(200, "application/json",
                      "{\"status\":\"ok\",\"reboot\":true}");
        netManager.scheduleReboot();
    });

    /* Heartbeat on the addressable status LED. Persisted, so it sticks. */
    server.on("/api/led/heartbeat", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!statusLed.hasHeartbeat())
        {
            request->send(409, "application/json",
                          "{\"error\":\"no LED is assigned to the heartbeat\"}");
            return;
        }

        bool enable = true;

        if (request->hasParam("enabled", true))
        {
            String v = request->getParam("enabled", true)->value();
            enable = (v == "1" || v == "true");
        }

        statusLed.heartbeat(enable);

        request->send(200, "application/json",
                      String("{\"status\":\"ok\",\"heartbeat\":") +
                          (enable ? "true" : "false") + "}");
    });

    /* Common brightness for every LED. */
    server.on("/api/led/brightness", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("percent", true))
        {
            request->send(400, "application/json",
                          "{\"error\":\"parameter 'percent' missing\"}");
            return;
        }

        long value = request->getParam("percent", true)->value().toInt();

        if (value < 1 || value > 100)
        {
            request->send(400, "application/json",
                          "{\"error\":\"percent out of range (1..100)\"}");
            return;
        }

        statusLed.brightness((uint8_t)value);

        request->send(200, "application/json",
                      String("{\"status\":\"ok\",\"brightness\":") + String(value) + "}");
    });
}

/* ------------------------------------------------------------------------- *
 * Bus monitor
 *
 * The ring holds raw cEMI; everything readable is worked out here, in the web
 * task, because the capture path runs inside knx.loop() next to the TP-UART's
 * timing. Frames go out as a chunked response formatted entry by entry - a
 * batch of two hundred as one String would be 20 KiB on a heap that has to
 * keep the tunnels alive.
 * ------------------------------------------------------------------------- */

namespace
{
struct MonitorCursor
{
    uint32_t seq;
    uint32_t remaining;
    uint8_t  phase; //!< 0 = open, 1 = entries, 2 = close, 3 = done
    bool     first;
};

/** Longest JSON an entry can produce, so a chunk never has to split one. */
const size_t MON_LINE_MAX = 416;

const char* apciName(uint16_t apci)
{
    switch (apci)
    {
    case 0x000: return "GroupValueRead";
    case 0x040: return "GroupValueResponse";
    case 0x080: return "GroupValueWrite";
    case 0x0C0: return "IndividualAddressWrite";
    case 0x100: return "IndividualAddressRead";
    case 0x140: return "IndividualAddressResponse";
    case 0x180: return "ADCRead";
    case 0x1C0: return "ADCResponse";
    case 0x1C8: return "SystemNetworkParameterRead";
    case 0x1C9: return "SystemNetworkParameterResponse";
    case 0x200: return "MemoryRead";
    case 0x240: return "MemoryResponse";
    case 0x280: return "MemoryWrite";
    case 0x300: return "DeviceDescriptorRead";
    case 0x340: return "DeviceDescriptorResponse";
    case 0x380: return "Restart";
    case 0x3D5: return "PropertyValueRead";
    case 0x3D6: return "PropertyValueResponse";
    case 0x3D7: return "PropertyValueWrite";
    case 0x3D8: return "PropertyDescriptionRead";
    case 0x3D9: return "PropertyDescriptionResponse";
    case 0x3DC: return "IndividualAddressSerialNumberRead";
    case 0x3DD: return "IndividualAddressSerialNumberResponse";
    case 0x3DE: return "IndividualAddressSerialNumberWrite";
    default:    return "";
    }
}

/*
 * What the frame actually is.
 *
 * The transport layer comes before any APCI, and skipping it was wrong in a
 * way that mattered: a T_Connect carries no second byte, so reading one as
 * APCI 0x000 turned every connection setup into a "GroupValueRead" - point to
 * point traffic that looked like group traffic in the list.
 *
 * The three GroupValue services also only exist towards a group address. On a
 * physical destination the same APCI means something else, so it is shown as
 * a number rather than under a name it does not carry.
 */
const char* serviceName(const uint8_t* tpdu, uint8_t tpduLen, bool group,
                        char* scratch, size_t scratchLen)
{
    if (tpduLen < 1) return "";

    uint8_t t = tpdu[0];

    if (t == 0x80) return "T_Connect";
    if (t == 0x81) return "T_Disconnect";
    if ((t & 0xC3) == 0xC2) return "T_ACK";
    if ((t & 0xC3) == 0xC3) return "T_NAK";

    if (tpduLen < 2) return "";

    uint16_t apci = (uint16_t)(((t & 0x03) << 8) | tpdu[1]);

    // Restart carries its type and the response flag in the APCI's low bits.
    if ((apci & 0x3C0) == 0x380)
    {
        return (apci & 0x020) ? "A_Restart_Response" : "A_Restart";
    }

    /*
     * The three group services carry a value of up to six bits inside the
     * APCI itself, so only the top four bits are the code. Matching the whole
     * word left every "on" telegram (APCI 0x081) without a name while "off"
     * (0x080) got one - the most common telegram on any installation, and the
     * one you look for first.
     */
    if (apci < 0x0C0) apci &= 0x3C0;

    if (!group && apci <= 0x080)
    {
        snprintf(scratch, scratchLen, "APCI 0x%03X", apci);
        return scratch;
    }

    /*
     * A_SecureService (AN158): the Security Control Field after the APCI
     * tells what it carries - bit 7 tool access, bits 2..0 the service.
     */
    if (apci == 0x3F1)
    {
        if (tpduLen < 3) return "SecureService";

        uint8_t     scf  = tpdu[2];
        const char* kind = "SecureService";
        switch (scf & 0x07)
        {
        case 0x00: kind = "SecureData"; break;
        case 0x02: kind = "SecureSyncRequest"; break;
        case 0x03: kind = "SecureSyncResponse"; break;
        }
        snprintf(scratch, scratchLen, "%s%s", kind, (scf & 0x80) ? " (Tool Access)" : "");
        return scratch;
    }

    return apciName(apci);
}

const char* priorityName(uint8_t ctrl1)
{
    switch (ctrl1 & 0x0C)
    {
    case 0x00: return "system";
    case 0x04: return "normal";
    case 0x08: return "urgent";
    default:   return "low";
    }
}

/** One captured frame as JSON, or 0 when it does not decode as L_Data. */
int monitorEntryJson(char* out, size_t max, uint32_t seq,
                     const BusMonitor::Entry& entry, bool first)
{
    const uint8_t* cemi = entry.raw;
    uint16_t       ctrl = (uint16_t)(2 + cemi[1]);

    // A frame from before the last restart: "b" marks it, and "e" gives its
    // time of day, since its ms count the uptime of a run that has ended.
    bool     prior = (entry.side & BusMonitor::SIDE_PRIOR) != 0;
    uint64_t base  = busMonitor.priorEpochBase();
    char     when[40] = "";

    if (prior)
    {
        snprintf(when, sizeof(when), base ? ",\"b\":1,\"e\":%llu" : ",\"b\":1",
                 (unsigned long long)(base + entry.ms));
    }

    char head[112];
    snprintf(head, sizeof(head), "%s{\"s\":%lu,\"ms\":%lu,\"t\":%u,\"o\":%u%s",
             first ? "" : ",", (unsigned long)seq, (unsigned long)entry.ms,
             (unsigned)(entry.side & 0x03), (unsigned)entry.outgoing, when);

    // Anything that is not a full L_Data header still belongs in the list -
    // silently dropping a frame is worse than showing it raw. Management
    // frames (M_Prop*, message code 0xF*) share the tunnel with bus traffic
    // and carry no addresses; reading one as L_Data invented senders like
    // "3.8.16" and cost a misdiagnosis.
    bool isData = entry.stored >= 2 &&
                  (cemi[0] == 0x11 || cemi[0] == 0x29 || cemi[0] == 0x2E);

    // The frame as it was captured, for a report. "cut" says how many
    // octets beyond it the frame had - the ring keeps RAW_MAX, the frames
    // carried over a restart even fewer.
    char raw[2 * BusMonitor::RAW_MAX + 1] = {0};
    for (uint8_t i = 0; i < entry.stored; i++)
    {
        snprintf(raw + 2 * i, 3, "%02X", cemi[i]);
    }

    char cut[16] = "";
    if (entry.length > entry.stored)
    {
        snprintf(cut, sizeof(cut), ",\"cut\":%u", (unsigned)(entry.length - entry.stored));
    }

    if (!isData || entry.stored < ctrl + 7)
    {
        return snprintf(out, max, "%s%s,\"raw\":\"%s\"}", head, cut, raw);
    }

    uint8_t  ctrl1 = cemi[ctrl];
    uint8_t  ctrl2 = cemi[ctrl + 1];
    uint16_t src   = (uint16_t)((cemi[ctrl + 2] << 8) | cemi[ctrl + 3]);
    uint16_t dst   = (uint16_t)((cemi[ctrl + 4] << 8) | cemi[ctrl + 5]);
    uint8_t  count = cemi[ctrl + 6];
    bool     group = (ctrl2 & 0x80) != 0;

    char source[16];
    snprintf(source, sizeof(source), "%u.%u.%u",
             (src >> 12) & 0x0F, (src >> 8) & 0x0F, src & 0xFF);

    char target[16];
    if (group)
    {
        snprintf(target, sizeof(target), "%u/%u/%u",
                 (dst >> 11) & 0x1F, (dst >> 8) & 0x07, dst & 0xFF);
    }
    else
    {
        snprintf(target, sizeof(target), "%u.%u.%u",
                 (dst >> 12) & 0x0F, (dst >> 8) & 0x0F, dst & 0xFF);
    }

    const uint8_t* tpdu    = cemi + ctrl + 7;
    uint8_t        tpduLen = (uint8_t)(entry.stored - (ctrl + 7));

    char     service[40] = {0};
    char     data[2 * BusMonitor::RAW_MAX + 1] = {0};
    const char* name = serviceName(tpdu, tpduLen, group, service, sizeof(service));

    if (tpduLen >= 2)
    {
        if (count <= 1)
        {
            // A value of six bits or less rides in the APCI byte itself.
            snprintf(data, sizeof(data), "%02X", tpdu[1] & 0x3F);
        }
        else
        {
            for (uint8_t i = 2; i < tpduLen; i++)
            {
                snprintf(data + 2 * (i - 2), 3, "%02X", tpdu[i]);
            }
        }
    }

    /*
     * An L_Data.con is the answer to a tunnel client's own frame and carries
     * that frame's addresses and TPDU. Without saying so, every telegram ETS
     * or sb-project puts on the bus shows up twice on the tunnel side. The
     * lowest CTRL1 bit tells whether the frame made it: 1 = error.
     */
    unsigned confirm = (cemi[0] == 0x2E) ? ((ctrl1 & 0x01) ? 2u : 1u) : 0u;

    return snprintf(out, max,
                    "%s,\"src\":\"%s\",\"dst\":\"%s\",\"g\":%u,\"p\":\"%s\","
                    "\"r\":%u,\"h\":%u,\"x\":%u,\"n\":%u,\"c\":%u,"
                    "\"a\":\"%s\",\"d\":\"%s\",\"cemi\":\"%s\"%s}",
                    head, source, target, group ? 1u : 0u, priorityName(ctrl1),
                    (ctrl1 & 0x20) ? 0u : 1u,          // bit clear means repeated
                    (ctrl2 >> 4) & 0x07,
                    (ctrl1 & 0x80) ? 0u : 1u,          // bit clear means extended
                    (unsigned)count, confirm, name, data, raw, cut);
}

String monitorStateJson()
{
    String json = "{";
    json += "\"available\":" + String(busMonitor.available() ? "true" : "false") + ",";
#ifdef SBIP_MONITOR_HOOK
    json += "\"hook\":true,";
#else
    json += "\"hook\":false,";
#endif
    json += "\"state\":\"" + monitorStateName() + "\",";
    json += "\"capacity\":" + String(busMonitor.capacity()) + ",";
    json += "\"count\":" + String(busMonitor.count()) + ",";
    json += "\"written\":" + String(busMonitor.written()) + ",";
    json += "\"oldest\":" + String(busMonitor.oldest()) + ",";
    json += "\"missed\":" + String(busMonitor.missed()) + ",";
    json += "\"sides\":" + String(busMonitor.sides()) + ",";
    json += "\"stop_full\":" + String(busMonitor.stopWhenFull() ? "true" : "false") + ",";

    static const char* const TRIGGERS[] = {"now", "ga", "repeat", "secure"};
    json += "\"trigger_mode\":\"" + String(TRIGGERS[busMonitor.trigger()]) + "\",";
    json += "\"trigger\":\"" + formatGroupAddress(busMonitor.triggerAddress()) + "\",";
    json += "\"pre\":" + String(busMonitor.preTrigger()) + ",";
    json += "\"post\":" + String(busMonitor.postTrigger()) + ",";
    json += "\"triggered\":" + String(busMonitor.triggered() ? "true" : "false") + ",";
    json += "\"trigger_seq\":" + String(busMonitor.triggerSeq()) + ",";

    /*
     * Both read next to each other, both in milliseconds.
     *
     * The browser turns the uptime stamp of a frame into a time of day with
     * epoch_ms - (now_ms - ms). A whole second epoch made that difference
     * jitter by up to a second between polls, which showed up as the fraction
     * of a second changing every time the list was reloaded.
     */
    struct timeval tv;
    gettimeofday(&tv, nullptr);
    uint32_t nowMs = millis();

    json += "\"now_ms\":" + String(nowMs) + ",";
    json += "\"epoch_ms\":" +
            String(TimeService::clockValid()
                       ? (uint64_t)tv.tv_sec * 1000ULL + (uint64_t)(tv.tv_usec / 1000)
                       : 0ULL);
    json += "}";
    return json;
}

int hexDigit(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}
} // namespace

static void registerMonitorRoutes()
{
    /*
     * Exact, not the default match.
     *
     * AsyncURIMatcher's backward compatible mode lets "/api/monitor" answer
     * "/api/monitor/frames" as well, and the first registered handler wins -
     * so the state document came back where the frame list was expected and
     * the dashboard silently showed nothing.
     */
    server.on(AsyncURIMatcher::exact("/api/monitor"), HTTP_GET,
              [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", monitorStateJson());
    });

    server.on("/api/monitor/start", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!busMonitor.available())
        {
            request->send(409, "application/json",
                          "{\"error\":\"no PSRAM, the bus monitor is unavailable\"}");
            return;
        }

        auto param = [request](const char* name, String& out) -> bool {
            if (request->hasParam(name, true))
            {
                out = request->getParam(name, true)->value();
                return true;
            }
            return false;
        };

        uint8_t             sides   = BusMonitor::WATCH_IP | BusMonitor::WATCH_TP |
                                      BusMonitor::WATCH_TUNNEL;
        BusMonitor::Trigger mode    = BusMonitor::TRG_NOW;
        uint16_t            address = 0;
        uint32_t            pre     = 0;
        uint32_t            post    = 0;
        bool                full    = false;
        String              value;

        if (param("sides", value))
        {
            sides = 0;
            // "tunnel" before "tp": indexOf would otherwise never see it.
            if (value.indexOf("tunnel") >= 0) sides |= BusMonitor::WATCH_TUNNEL;
            if (value.indexOf("tp") >= 0)     sides |= BusMonitor::WATCH_TP;
            if (value.indexOf("ip") >= 0)     sides |= BusMonitor::WATCH_IP;

            if (sides == 0)
            {
                request->send(400, "application/json",
                              "{\"error\":\"sides must name tp, ip or tunnel\"}");
                return;
            }
        }

        if (param("trigger_mode", value))
        {
            if (value == "ga")          mode = BusMonitor::TRG_GA;
            else if (value == "repeat") mode = BusMonitor::TRG_REPEAT;
            else if (value == "secure") mode = BusMonitor::TRG_SECURE;
            else if (value != "now")
            {
                request->send(400, "application/json",
                              "{\"error\":\"trigger_mode must be now, ga, repeat or secure\"}");
                return;
            }
        }

        if (param("trigger", value)) address = parseGroupAddress(value);

        if (mode == BusMonitor::TRG_GA && address == 0)
        {
            request->send(400, "application/json",
                          "{\"error\":\"trigger_mode=ga needs a group address\"}");
            return;
        }

        if (param("pre", value))  pre  = (uint32_t)max(0L, value.toInt());
        if (param("post", value)) post = (uint32_t)max(0L, value.toInt());
        if (param("stop_full", value)) full = (value == "1" || value == "true");

        if (!busMonitor.start(sides, mode, address, pre, post, full))
        {
            request->send(409, "application/json",
                          "{\"error\":\"the ring is full and set to stop - clear it first\"}");
            return;
        }
        request->send(200, "application/json", monitorStateJson());
    });

    server.on("/api/monitor/stop", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;
        busMonitor.stop();
        request->send(200, "application/json", monitorStateJson());
    });

    server.on("/api/monitor/clear", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;
        busMonitor.clear();
        request->send(200, "application/json", monitorStateJson());
    });

    /*
     * Put a group telegram on the bus. The device knows no data point types -
     * the filter table holds addresses, nothing else - so the value is taken
     * as raw octets and interpreted by whoever receives it.
     */
    server.on("/api/knx/write", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("ga", true) || !request->hasParam("value", true))
        {
            request->send(400, "application/json",
                          "{\"error\":\"parameter 'ga' or 'value' missing\"}");
            return;
        }

        uint16_t address = parseGroupAddress(request->getParam("ga", true)->value());

        if (address == 0)
        {
            request->send(400, "application/json",
                          "{\"error\":\"0/0/0 is the broadcast address\"}");
            return;
        }

        String  hex = request->getParam("value", true)->value();
        uint8_t payload[KnxLink::GROUP_VALUE_MAX];
        uint8_t length = 0;

        for (unsigned i = 0; i < hex.length() && length < sizeof(payload); i++)
        {
            char c = hex[i];
            if (c == ' ' || c == ',' || c == ':') continue;

            int high = hexDigit(c);
            int low  = (i + 1 < hex.length()) ? hexDigit(hex[i + 1]) : -1;

            if (high < 0 || low < 0)
            {
                request->send(400, "application/json",
                              "{\"error\":\"the value is not a pair of hex digits\"}");
                return;
            }

            payload[length++] = (uint8_t)((high << 4) | low);
            i++;
        }

        if (length == 0)
        {
            request->send(400, "application/json", "{\"error\":\"no value given\"}");
            return;
        }

        bool packed = request->hasParam("short", true) &&
                      request->getParam("short", true)->value() == "1";

        if (packed && (length != 1 || payload[0] > 0x3F))
        {
            request->send(400, "application/json",
                          "{\"error\":\"the short form holds one value of six bits\"}");
            return;
        }

        if (!knxLink.queueGroupValue(address, payload, length, packed))
        {
            request->send(503, "application/json",
                          "{\"error\":\"the previous telegram has not gone out yet\"}");
            return;
        }

        sysLog.printf("KNX: sending %u/%u/%u on request\n",
                      (address >> 11) & 0x1F, (address >> 8) & 0x07, address & 0xFF);

        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });

    /*
     * A slice of the ring. Without "from" it answers with the newest "max"
     * frames, which is what the dashboard wants while it follows the traffic.
     */
    server.on("/api/monitor/frames", HTTP_GET, [](AsyncWebServerRequest* request) {
        uint32_t max = 200;

        if (request->hasParam("max"))
        {
            long value = request->getParam("max")->value().toInt();
            if (value > 0) max = (uint32_t)value;
        }
        if (max > 500) max = 500;

        uint32_t written = busMonitor.written();
        uint32_t from    = (written > max) ? written - max : 0;

        if (request->hasParam("from"))
        {
            from = (uint32_t)strtoul(request->getParam("from")->value().c_str(),
                                     nullptr, 10);
        }
        if (from < busMonitor.oldest()) from = busMonitor.oldest();

        auto cursor = std::make_shared<MonitorCursor>(MonitorCursor{from, max, 0, true});

        AsyncWebServerResponse* response = request->beginChunkedResponse(
            "application/json", [cursor](uint8_t* buffer, size_t maxLen, size_t) -> size_t {
                size_t used = 0;

                if (cursor->phase == 0)
                {
                    buffer[used++] = '[';
                    cursor->phase  = 1;
                }

                while (cursor->phase == 1 && used + MON_LINE_MAX <= maxLen)
                {
                    BusMonitor::Entry entry;

                    if (cursor->remaining == 0 || !busMonitor.at(cursor->seq, entry))
                    {
                        cursor->phase = 2;
                        break;
                    }

                    int n = monitorEntryJson((char*)buffer + used, MON_LINE_MAX,
                                             cursor->seq, entry, cursor->first);

                    // snprintf reports what it wanted, not what it wrote, so a
                    // value at the limit means the entry was cut off.
                    if (n <= 0 || (size_t)n >= MON_LINE_MAX)
                    {
                        cursor->phase = 2;
                        break;
                    }

                    used += (size_t)n;
                    cursor->first = false;
                    cursor->seq++;
                    cursor->remaining--;
                }

                if (cursor->phase == 2 && used < maxLen)
                {
                    buffer[used++] = ']';
                    cursor->phase  = 3;
                }

                return used;
            });

        response->addHeader("Cache-Control", "no-store");
        response->addHeader("X-Mon-Oldest", String(busMonitor.oldest()));
        response->addHeader("X-Mon-Written", String(written));
        request->send(response);
    });
}

/* ------------------------------------------------------------------------- *
 * Programming the SB-Interface
 *
 * Every job takes the KNX UART away from the stack for a few seconds, so all
 * of these only kick one off and answer straight away. The dashboard polls
 * /api/lpc for the outcome.
 * ------------------------------------------------------------------------- */

static void registerLpcRoutes()
{
    server.on(AsyncURIMatcher::exact("/api/lpc"), HTTP_GET,
              [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", lpcIsp.statusJson());
    });

    auto startJob = [](AsyncWebServerRequest* request, bool flash, bool run) {
        if (!mutationAllowed(request)) return;

        String error;
        bool   ok = run     ? lpcIsp.startRun(error)
                    : flash ? lpcIsp.startFlash(error)
                            : lpcIsp.startProbe(error);

        if (!ok)
        {
            request->send(409, "application/json",
                          String("{\"error\":\"") + jsonEscape(error) + "\"}");
            return;
        }
        request->send(202, "application/json", lpcIsp.statusJson());
    };

    server.on("/api/lpc/probe", HTTP_POST, [startJob](AsyncWebServerRequest* request) {
        startJob(request, false, false);
    });

    server.on("/api/lpc/run", HTTP_POST, [startJob](AsyncWebServerRequest* request) {
        startJob(request, false, true);
    });

    server.on("/api/lpc/write", HTTP_POST, [startJob](AsyncWebServerRequest* request) {
        startJob(request, true, false);
    });

    // Fetches the file into the same staging buffer an upload fills. Writing
    // it stays the separate /api/lpc/write step.
    server.on("/api/lpc/fetch", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        String error;
        if (!lpcIsp.startFetch(error))
        {
            request->send(409, "application/json",
                          String("{\"error\":\"") + jsonEscape(error) + "\"}");
            return;
        }
        request->send(202, "application/json", lpcIsp.statusJson());
    });

    /*
     * Upload of the image, multipart field "firmware". Intel Hex or raw
     * binary; nothing is written to the LPC here, the file only lands in the
     * staging buffer so /api/lpc/write can be a separate, deliberate step.
     */
    server.on(
        "/api/lpc/upload", HTTP_POST,
        [](AsyncWebServerRequest* request) {
            if (!mutationAllowed(request)) return;
            if (!g_lpcUpload.holds(request))
            {
                uploadRefused(request);
                return;
            }
            g_lpcUpload.close();

            String error;
            bool   ok = g_lpcUploadError.isEmpty() && lpcIsp.uploadEnd(error);

            if (!ok)
            {
                if (!g_lpcUploadError.isEmpty()) error = g_lpcUploadError;
                discardLpcUpload();
                request->send(400, "application/json",
                              String("{\"error\":\"") + jsonEscape(error) + "\"}");
                return;
            }
            g_lpcUploading = false;
            request->send(200, "application/json", lpcIsp.statusJson());
        },
        [](AsyncWebServerRequest* request, String filename, size_t index,
           uint8_t* data, size_t len, bool final) {
            if (index == 0)
            {
                if (!bodyAllowed(request) || !g_lpcUpload.open(request))
                {
                    sysLog.println("LPC: upload refused");
                    return;
                }
                g_lpcUploadError = "";

                String error;
                if (!lpcIsp.uploadBegin(error))
                {
                    g_lpcUploadError = error;
                    return;
                }
                g_lpcUploading = true;
                sysLog.printf("LPC: upload start: %s\n", logSafe(filename).c_str());
            }

            if (len && g_lpcUpload.holds(request) && g_lpcUploadError.isEmpty())
            {
                if (!lpcIsp.uploadData(data, len))
                {
                    g_lpcUploadError = "the file was rejected";
                }
            }

            (void)final;
        });
}

/*
 * TLS state and the certificate. Reading is harmless: everything in it is
 * shown to anyone who opens a connection.
 */
static void registerTlsRoutes()
{
    server.on(AsyncURIMatcher::exact("/api/tls"), HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", TlsCert::json());
    });

    server.on("/api/tls/certificate.pem", HTTP_GET, [](AsyncWebServerRequest* request) {
        String pem = TlsCert::pem();
        if (pem.isEmpty())
        {
            request->send(503, "application/json", "{\"error\":\"no certificate\"}");
            return;
        }
        AsyncWebServerResponse* response =
            request->beginResponse(200, "application/x-pem-file", pem);
        response->addHeader("Content-Disposition",
                            "attachment; filename=\"" + netManager.deviceName() + ".pem\"");
        request->send(response);
    });

    /*
     * A certificate from outside: PEM files with the chain and the private
     * key, whatever the fields are called. All of them are simply put one
     * after the other, tlsImport() finds its way through.
     */
    server.on(
        AsyncURIMatcher::exact("/api/tls/certificate"), HTTP_POST,
        [](AsyncWebServerRequest* request) {
            if (!mutationAllowed(request)) return;
            if (!g_certUpload.holds(request))
            {
                uploadRefused(request);
                return;
            }
            g_certUpload.close();

            String error = g_certError;
            bool   ok    = error.isEmpty() && TlsCert::install(g_certText, g_certLength + 1, error);
            discardCertUpload();

            if (!ok)
            {
                request->send(400, "application/json",
                              String("{\"error\":\"") + jsonEscape(error) + "\"}");
                return;
            }
            request->send(200, "application/json", TlsCert::json());
        },
        [](AsyncWebServerRequest* request, String filename, size_t index,
           uint8_t* data, size_t len, bool final) {
            (void)filename;
            (void)final;

            if (index == 0)
            {
                if (!bodyAllowed(request) || !g_certUpload.open(request))
                {
                    sysLog.println("TLS: upload refused");
                    return;
                }
                if (g_certText == nullptr)
                {
                    g_certError = "";
                    g_certText  = (char*)heap_caps_calloc_prefer(1, TlsCert::INSTALL_MAX + 1, 2,
                                                                 MALLOC_CAP_SPIRAM, MALLOC_CAP_8BIT);
                    if (g_certText == nullptr) g_certError = "out of memory";
                }
                else if (g_certLength < TlsCert::INSTALL_MAX)
                {
                    // The next file. The last line of the one before may have
                    // come without a line break.
                    g_certText[g_certLength++] = '\n';
                }
            }

            if (!g_certUpload.holds(request) || g_certText == nullptr) return;

            if (len > TlsCert::INSTALL_MAX - g_certLength)
            {
                g_certError = "too large for a certificate";
                return;
            }
            memcpy(g_certText + g_certLength, data, len); // zeroed, so always terminated
            g_certLength += len;
        });

    server.on("/api/tls/renew", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        String error;
        if (!TlsCert::renew(error))
        {
            request->send(500, "application/json",
                          String("{\"error\":\"") + jsonEscape(error) + "\"}");
            return;
        }
        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });
}

/*
 * Plain HTTP outside the provisioning access point.
 *
 * A browser is sent on to HTTPS. The API is refused instead of redirected:
 * a client that has just sent a password in clear should hear about it, and
 * one that drops its query string on the way should not get a wrong answer.
 *
 * No Strict-Transport-Security on purpose. With a certificate the browser
 * does not know, that header takes away the button that accepts it.
 */
static void registerRedirect()
{
    redirector.onNotFound([](AsyncWebServerRequest* request) {
        if (!TlsCert::context())
        {
            request->send(503, "text/plain",
                          "No certificate could be created. See the log on the serial console.");
            return;
        }
        if (request->url().startsWith("/api/") ||
            !(request->method() == HTTP_GET || request->method() == HTTP_HEAD))
        {
            request->send(403, "application/json", "{\"error\":\"HTTPS required\"}");
            return;
        }

        // The Host header goes into a header of ours, so only what a host
        // name or an address consists of may pass.
        String host = hostOnly(request->host());
        bool   ok   = host.length() > 0 && host.length() <= 255;
        for (size_t i = 0; ok && i < host.length(); i++)
        {
            char c = host[i];
            ok = isalnum((unsigned char)c) || strchr(".-:[]", c) != nullptr;
        }

        // Not redirect(): its empty body never reaches the library's send(),
        // and the answer waits for lwIP's delayed ACK, a quarter of a second.
        AsyncWebServerResponse* response =
            request->beginResponse(302, "text/plain", "HTTPS required");
        response->addHeader("Location",
                            "https://" + (ok ? host : netManager.currentIp()) + "/");
        request->send(response);
    });
}

/** Hand an accepted connection to the web server that is to answer it. */
static void serve(AsyncWebServer& target, AsyncClient* client, uint32_t timeout)
{
    // Seconds without a word from the other side, until the request is there.
    client->setRxTimeout(timeout);

    if (!AsyncWebServerRequest::create(&target, client))
    {
        client->abort();
        delete client;
    }
}

/** Get rid of a connection from a public address. The client is gone then. */
static bool turnedAway(AsyncClient* client, NetGuard::Service service)
{
    if (netGuard.admit(ntohl(client->getRemoteAddress()), service)) return false;

    client->abort();
    delete client;
    return true;
}

static void listen()
{
    httpPort.onClient([](void*, AsyncClient* client) {
        if (client == nullptr || turnedAway(client, NetGuard::HTTP)) return;

        // The provisioning access point stays plain: phones only open the
        // sign-in page over HTTP, and there is no name to certify yet.
        // Three seconds is what AsyncWebServer sets for its own connections.
        serve(netManager.isApMode() ? server : redirector, client, 3);
    }, nullptr);

    httpsPort.onClient([](void*, AsyncClient* client) {
        if (client == nullptr || turnedAway(client, NetGuard::HTTPS)) return;

        if (!TlsTransport::attach(client, TlsCert::context(), TlsCert::maxConnections()))
        {
            client->abort();
            delete client;
            return;
        }
        // Longer than all others take together for their handshakes. This one
        // may have to wait for them, and that is not the client's silence.
        serve(server, client, 10);
    }, nullptr);

    httpPort.setNoDelay(true);
    httpsPort.setNoDelay(true);
    httpPort.begin();
    httpsPort.begin();
}

void webServerBegin()
{
    TlsCert::begin();

    server.on("/", HTTP_GET, [](AsyncWebServerRequest* request) {
        // Stream straight out of PROGMEM. The const char* overload would copy
        // the whole page into a heap String and re-substring it per ACK, which
        // truncates the page once the heap is fragmented.
        request->send(200, "text/html", (const uint8_t*)index_html,
                      sizeof(index_html) - 1);
    });

    server.on("/api/status", HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", statusJson());
    });

    // Fixed at flash time, so it has no business in a document the dashboard
    // fetches every two seconds.
    server.on("/api/partitions", HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "application/json", OtaService::partitionTableJson());
    });

    /*
     * A slice of the captured log, sent in pieces straight out of the ring.
     *
     * Without "from" it answers with the newest "bytes". With it, the slice
     * starts at that absolute position, which is what lets the dashboard
     * scroll through half a megabyte without holding all of it.
     */
    server.on(AsyncURIMatcher::exact("/api/log"), HTTP_GET,
              [](AsyncWebServerRequest* request) {
        size_t want = 8192;

        if (request->hasParam("bytes"))
        {
            long value = request->getParam("bytes")->value().toInt();
            if (value > 0) want = (size_t)value;
        }

        // More than the ring holds cannot exist, and asking for it would keep
        // the chunked response alive over an empty buffer.
        if (want > sysLog.capacity()) want = sysLog.capacity();
        if (want == 0) want = 1;

        uint64_t from = (sysLog.written() > want) ? sysLog.written() - want : 0;

        if (request->hasParam("from"))
        {
            from = strtoull(request->getParam("from")->value().c_str(), nullptr, 10);
        }
        if (from < sysLog.oldest())
        {
            from = sysLog.oldest();
        }

        auto cursor = std::make_shared<std::pair<uint64_t, size_t>>(from, want);

        AsyncWebServerResponse* response = request->beginChunkedResponse(
            "text/plain", [cursor](uint8_t* buffer, size_t maxLen, size_t) -> size_t {
                if (cursor->second == 0) return 0;
                size_t chunk = (cursor->second < maxLen) ? cursor->second : maxLen;
                size_t n = sysLog.copyFrom(cursor->first, (char*)buffer, chunk);
                cursor->second -= n;
                return n;
            });

        // The client positions its window from these.
        response->addHeader("Cache-Control", "no-store");
        response->addHeader("X-Log-From", String((unsigned long)from));
        response->addHeader("X-Log-Oldest", String((unsigned long)sysLog.oldest()));
        response->addHeader("X-Log-Written", String((unsigned long)sysLog.written()));

        if (request->hasParam("download"))
        {
            response->addHeader("Content-Disposition",
                                "attachment; filename=\"sbip-log.txt\"");
        }

        request->send(response);
    });

    server.on("/api/log/clear", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;
        sysLog.clear();
        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });

    /* What survived the last reset. Small enough to send in one piece. */
    server.on("/api/log/reset", HTTP_GET, [](AsyncWebServerRequest* request) {
        request->send(200, "text/plain", sysLog.rtcTail());
    });

    server.on("/api/log/keep", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        bool enable = true;
        if (request->hasParam("enabled", true))
        {
            String value = request->getParam("enabled", true)->value();
            enable = (value == "1" || value == "true");
        }

        sysLog.keepAcrossReset(enable);
        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });

    server.on("/api/auth", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        String user = request->hasParam("user", true)
                          ? request->getParam("user", true)->value()
                          : String();
        String pass = request->hasParam("password", true)
                          ? request->getParam("password", true)->value()
                          : String();
        String error;

        if (!Auth::set(user, pass, error))
        {
            request->send(400, "application/json",
                          String("{\"error\":\"") + jsonEscape(error) + "\"}");
            return;
        }

        request->send(200, "application/json",
                      "{\"status\":\"ok\",\"reboot_required\":true}");
    });

    // Turn away public IP addresses, see src/net_guard.h.
    server.on("/api/net/guard", HTTP_POST, [](AsyncWebServerRequest* request) {
        if (!mutationAllowed(request)) return;

        if (!request->hasParam("enabled", true))
        {
            request->send(400, "application/json", "{\"error\":\"missing enabled\"}");
            return;
        }

        const String value  = request->getParam("enabled", true)->value();
        const bool   enable = value == "1" || value == "true";

        if (enable && NetGuard::isPublic(ntohl(request->client()->getRemoteAddress())))
        {
            request->send(409, "application/json",
                          "{\"error\":\"your own address is public, this would lock you out\"}");
            return;
        }

        netGuard.enable(enable);
        request->send(200, "application/json", "{\"status\":\"ok\"}");
    });

    registerCaptivePortalRoutes();
    registerWifiRoutes();
    registerKnxRoutes();
    registerTimeRoutes();
    registerHardwareRoutes();
    registerOtaRoutes();
    registerLpcRoutes();
    registerMonitorRoutes();
    registerTlsRoutes();
    registerRedirect();

    // After the routes: the middleware wraps whatever is registered.
    Auth::attach(server);

    listen();
    sysLog.println("Web server started, HTTPS on port 443");
}
