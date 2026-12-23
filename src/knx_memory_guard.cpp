/*
 *  knx_memory_guard.cpp - Address and length of the memory services.
 */

#include "knx_memory_guard.h"

namespace knxmemory
{

Result check(uint16_t apduType, const uint8_t* data, uint16_t length, uint32_t memorySize)
{
    uint8_t  header;     // octets before the data
    uint32_t start = 0;
    uint32_t end   = memorySize;
    bool     write = false;

    switch (apduType)
    {
        case 0x280: // A_Memory_Write
            write = true;
            // fall through
        case 0x200: // A_Memory_Read
            header = 3;
            break;

        case 0x2C2: // A_UserMemory_Write
        case 0x3CA: // A_RouterMemory_Write
            write = true;
            // fall through
        case 0x2C0: // A_UserMemory_Read
            header = 4;
            break;

        case 0x3C3: // A_FilterTable_Write
            write = true;
            // fall through
        case 0x3C1: // A_FilterTable_Read
            header = 4;
            start  = FILTER_TABLE_START;
            end    = FILTER_TABLE_END < memorySize ? FILTER_TABLE_END : memorySize;
            break;

        case 0x1FB: // A_MemoryExtended_Write
            write = true;
            // fall through
        case 0x1FD: // A_MemoryExtended_Read
            header = 5;
            break;

        default:
            return ACCEPTED;
    }

    if (length < header) return DATA_VOID;

    uint16_t number;
    uint32_t address;

    switch (apduType)
    {
        case 0x200:
        case 0x280:
            number  = data[0] & 0x3F;
            address = ((uint32_t)data[1] << 8) | data[2];
            break;

        case 0x2C0:
        case 0x2C2:
            number  = data[1] & 0x0F;
            address = ((uint32_t)(data[1] & 0xF0) << 12) | ((uint32_t)data[2] << 8) | data[3];
            break;

        case 0x1FB:
        case 0x1FD:
            number  = data[1];
            address = ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 8) | data[4];
            break;

        default:
            number  = data[1];
            address = ((uint32_t)data[2] << 8) | data[3];
            break;
    }

    if (number == 0) return DATA_VOID;
    if (write && number > length - header) return DATA_VOID;
    if (header + number > MAX_APDU) return TOO_LONG;
    if (address < start || address >= end || number > end - address) return ADDRESS_VOID;
    return ACCEPTED;
}

} // namespace knxmemory

/** Called by the stack, see scripts/patch_knx.py 41. */
uint8_t sbipMemoryCheck(uint16_t apduType, const uint8_t* data, uint16_t length, uint32_t memorySize)
{
    return knxmemory::check(apduType, data, length, memorySize);
}
