/*
 *  net_address.h - Which IPv4 addresses can only come from a private network.
 *
 *  Pure logic without Arduino, testable on the host. Addresses are in host
 *  order: 192.168.1.10 is 0xC0A8010A.
 */
#pragma once

#include <stdint.h>

namespace netaddr
{
/** @return true if the first bits of both addresses are the same */
constexpr bool inNet(uint32_t ip, uint32_t net, uint8_t bits)
{
    return ((ip ^ net) >> (32 - bits)) == 0;
}

/**
 * Addresses the internet does not route, so nobody out there has one.
 *
 * Everything not listed counts as public, reserved blocks included.
 */
constexpr bool isPrivate(uint32_t ip)
{
    return inNet(ip, 0x0A000000, 8) ||   // 10.0.0.0/8
           inNet(ip, 0xAC100000, 12) ||  // 172.16.0.0/12
           inNet(ip, 0xC0A80000, 16) ||  // 192.168.0.0/16
           inNet(ip, 0xA9FE0000, 16) ||  // 169.254.0.0/16, no DHCP server around
           inNet(ip, 0x64400000, 10) ||  // 100.64.0.0/10, used by VPNs like Tailscale
           inNet(ip, 0x7F000000, 8) ||   // 127.0.0.0/8
           inNet(ip, 0x00000000, 8);     // 0.0.0.0/8, no address yet
}

/** @return true if ip is in the subnet of own. False without an address or a mask. */
constexpr bool sameSubnet(uint32_t ip, uint32_t own, uint32_t mask)
{
    return own != 0 && mask != 0 && ((ip ^ own) & mask) == 0;
}
} // namespace netaddr
