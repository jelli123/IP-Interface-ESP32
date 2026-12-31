/*
 *  net_address_test.cpp - Host test of the address ranges NetGuard lets in.
 *
 *  Both edges of every range: one address too many locks someone out of the
 *  device, one too few lets the internet in.
 */

#include <stdio.h>

#include "net_address.h"

using namespace netaddr;

static int failures = 0;

static constexpr uint32_t ip(uint8_t a, uint8_t b, uint8_t c, uint8_t d)
{
    return ((uint32_t)a << 24) | ((uint32_t)b << 16) | ((uint32_t)c << 8) | d;
}

static void expect(const char* name, bool actual, bool expected)
{
    bool ok = actual == expected;
    printf("%s %s\n", ok ? "ok   " : "FAIL ", name);
    if (!ok) failures++;
}

/** First and last address of a range are private, their neighbours are not. */
static void range(const char* name, uint32_t first, uint32_t last)
{
    expect(name, isPrivate(first) && isPrivate(last) && !isPrivate(first - 1) && !isPrivate(last + 1), true);
}

int main()
{
    range("10.0.0.0/8", ip(10, 0, 0, 0), ip(10, 255, 255, 255));
    range("172.16.0.0/12", ip(172, 16, 0, 0), ip(172, 31, 255, 255));
    range("192.168.0.0/16", ip(192, 168, 0, 0), ip(192, 168, 255, 255));
    range("169.254.0.0/16", ip(169, 254, 0, 0), ip(169, 254, 255, 255));
    range("100.64.0.0/10", ip(100, 64, 0, 0), ip(100, 127, 255, 255));
    range("127.0.0.0/8", ip(127, 0, 0, 0), ip(127, 255, 255, 255));

    expect("0.0.0.0 is no public address", isPrivate(ip(0, 0, 0, 0)), true);
    expect("1.1.1.1", isPrivate(ip(1, 1, 1, 1)), false);
    expect("8.8.8.8", isPrivate(ip(8, 8, 8, 8)), false);
    expect("203.0.113.5, documentation only, counts as public", isPrivate(ip(203, 0, 113, 5)), false);
    expect("255.255.255.255", isPrivate(ip(255, 255, 255, 255)), false);

    const uint32_t own = ip(198, 51, 100, 20);
    expect("same /24", sameSubnet(ip(198, 51, 100, 200), own, 0xFFFFFF00), true);
    expect("next /24", sameSubnet(ip(198, 51, 101, 1), own, 0xFFFFFF00), false);
    expect("/28, last address", sameSubnet(ip(198, 51, 100, 31), own, 0xFFFFFFF0), true);
    expect("/28, one further", sameSubnet(ip(198, 51, 100, 32), own, 0xFFFFFFF0), false);
    expect("interface without an address", sameSubnet(ip(8, 8, 8, 8), 0, 0xFFFFFF00), false);
    expect("a missing mask does not let everyone in", sameSubnet(ip(8, 8, 8, 8), own, 0), false);

    printf("\n%s: %d failure(s)\n", failures ? "FAILED" : "PASSED", failures);
    return failures ? 1 : 0;
}
