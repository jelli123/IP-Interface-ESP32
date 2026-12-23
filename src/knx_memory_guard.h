/*
 *  knx_memory_guard.h - Address and length of the memory services.
 *
 *  The stack hands the address and the number of octets of a memory service
 *  to memcpy() as they arrive: a write behind the KNX memory lands in the
 *  heap, a read gives foreign memory away. scripts/patch_knx.py (patch 41)
 *  asks here first, for memory, user memory, extended memory, router memory
 *  and the filter table.
 *
 *  Pure logic without Arduino, testable on the host.
 */
#pragma once

#include <stdint.h>

namespace knxmemory
{

/** The values are the return codes of 3/3/7 3.4.9, tables 3 and 4. */
enum Result : uint8_t
{
    ACCEPTED     = 0x00, //!< in range, or not a memory service
    TOO_LONG     = 0xF4, //!< the answer does not fit into a frame
    DATA_VOID    = 0xF8, //!< no octets asked for, or fewer sent than announced
    ADDRESS_VOID = 0xFD, //!< not entirely inside the memory
};

/** Filter table of mask 091A, see RouterObject in the stack's bau091A.cpp. */
const uint32_t FILTER_TABLE_START = 0x0200;
const uint32_t FILTER_TABLE_END   = 0x2200;

/** Longest APDU the stack can send, see TP_MAX_APDU in knx_link.cpp. */
const uint16_t MAX_APDU = 253;

/**
 * @param data        apdu.data(): the APCI's low octet, then the service data
 * @param length      octets in data
 * @param memorySize  size of the KNX memory, which starts at address 0
 */
Result check(uint16_t apduType, const uint8_t* data, uint16_t length, uint32_t memorySize);

} // namespace knxmemory
