/*
 *  net_guard.h - Turns away whoever comes from a public IP address.
 *
 *  The device belongs into a private network. A port forwarding in the
 *  internet router puts it into the internet all the same, and most of them
 *  leave the address of the sender as it is. So a public sender address means
 *  exactly that has happened, and nobody is served then:
 *
 *    HTTP, HTTPS  the connection is reset, before the TLS handshake
 *    KNX over TCP the connection is closed before the first frame
 *    KNX over UDP the datagram is dropped, the stack never sees it
 *
 *  The subnet of the device itself always passes, some networks use public
 *  addresses internally. What the device asks for on its own, NTP or an
 *  online update, has sockets of its own and is not affected.
 *
 *  This is no firewall. A router that puts its own address in place of the
 *  sender's defeats it, and so does a VPN - which is as it should be.
 *
 *  IPv4 only: the firmware never enables IPv6 on an interface.
 */
#pragma once

#include <Arduino.h>
#include <stdint.h>

class NetGuard
{
public:
    enum Service : uint8_t
    {
        HTTP,
        HTTPS,
        KNX_TCP,
        KNX_UDP
    };

    struct Refusals
    {
        uint32_t count;
        uint32_t ip;   //!< of the last one, host order
        uint32_t age;  //!< seconds since then
        Service  service;
    };

    /** Load the setting. Before the first service listens. */
    void begin();

    /** On by default. Applies to new connections at once, and is stored. */
    void enable(bool on);
    bool enabled() const { return _enabled; }

    /** Neither a private address nor one from a subnet of this device. */
    static bool isPublic(uint32_t ip);

    /**
     * Whether a sender may be served. Counts and reports it if not.
     *
     * Any task.
     *
     * @param ip host order, 192.168.1.10 is 0xC0A8010A
     */
    bool admit(uint32_t ip, Service service);

    Refusals refusals() const;

    static const char* serviceName(Service service);
    static String      text(uint32_t ip);

private:
    volatile bool _enabled = true;

    uint32_t _count    = 0;
    uint32_t _lastIp   = 0;
    uint32_t _lastAt   = 0;
    uint32_t _loggedAt = 0;
    Service  _service  = HTTP;
};

extern NetGuard netGuard;
