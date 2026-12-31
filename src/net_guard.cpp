/*
 *  net_guard.cpp - Turns away whoever comes from a public IP address.
 */

#include "net_guard.h"

#include <Preferences.h>
#include <WiFi.h>

#include "eth_interface.h"
#include "log_buffer.h"
#include "net_address.h"

NetGuard netGuard;

namespace
{
const char* GUARD_NS   = "sbip-guard";
const char* KEY_ENABLE = "en";

/** Once a device is in the internet somebody knocks all day long. */
const uint32_t LOG_INTERVAL_MS = 10UL * 60UL * 1000UL;

/** The web server and the KNX stack live in different tasks. */
portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;
} // namespace

void NetGuard::begin()
{
    Preferences prefs;
    if (prefs.begin(GUARD_NS, false))
    {
        _enabled = prefs.getBool(KEY_ENABLE, true);
        prefs.end();
    }
    if (!_enabled) sysLog.println("Guard: public IP addresses are let in");
}

void NetGuard::enable(bool on)
{
    Preferences prefs;
    if (prefs.begin(GUARD_NS, false))
    {
        prefs.putBool(KEY_ENABLE, on);
        prefs.end();
    }
    _enabled = on;
    sysLog.printf("Guard: public IP addresses are %s\n", on ? "turned away" : "let in");
}

bool NetGuard::isPublic(uint32_t ip)
{
    if (netaddr::isPrivate(ip)) return false;

    // Both interfaces: either may be the one in use. IPAddress keeps the
    // octets in network order.
    return !netaddr::sameSubnet(ip, ntohl(ethInterface.ipAddress()), ntohl(ethInterface.subnetMask())) &&
           !netaddr::sameSubnet(ip, ntohl((uint32_t)WiFi.localIP()), ntohl((uint32_t)WiFi.subnetMask()));
}

bool NetGuard::admit(uint32_t ip, Service service)
{
    if (!_enabled || !isPublic(ip)) return true;

    const uint32_t now = millis();

    portENTER_CRITICAL(&lock);
    const uint32_t count  = ++_count;
    const bool     report = count == 1 || (uint32_t)(now - _loggedAt) >= LOG_INTERVAL_MS;
    if (report) _loggedAt = now;
    _lastIp  = ip;
    _lastAt  = now;
    _service = service;
    portEXIT_CRITICAL(&lock);

    if (report)
    {
        sysLog.printf("Guard: %s turned away on %s, %lu so far - this device seems to be "
                      "reachable from the internet, check the port forwarding of the router\n",
                      text(ip).c_str(), serviceName(service), (unsigned long)count);
    }
    return false;
}

NetGuard::Refusals NetGuard::refusals() const
{
    portENTER_CRITICAL(&lock);
    Refusals r{_count, _lastIp, _lastAt, _service};
    portEXIT_CRITICAL(&lock);

    r.age = (millis() - r.age) / 1000;
    return r;
}

const char* NetGuard::serviceName(Service service)
{
    switch (service)
    {
        case HTTP:    return "HTTP";
        case HTTPS:   return "HTTPS";
        case KNX_TCP: return "KNX TCP";
        default:      return "KNX UDP";
    }
}

String NetGuard::text(uint32_t ip)
{
    return IPAddress(htonl(ip)).toString();
}
