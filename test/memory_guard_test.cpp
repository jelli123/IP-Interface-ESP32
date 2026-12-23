/*
 *  memory_guard_test.cpp - Host test of the address and length check of the
 *  memory services, 3/3/7 3.4.9, 3.5 and 3.6.
 */

#include <stdio.h>
#include <string.h>

#include "knx_memory_guard.h"

using namespace knxmemory;

static const uint32_t SIZE = 16384; // KNX_FLASH_SIZE in platformio.ini
static int failures = 0;

/** sent: octets of data behind the header, as in the telegram. */
static void expect(const char* name, uint16_t apci, uint8_t number, uint32_t address, uint16_t sent, Result expected)
{
    uint8_t  data[300];
    uint16_t header;
    memset(data, 0, sizeof(data));
    data[0] = (uint8_t)apci;

    if (apci == 0x200 || apci == 0x280)
    {
        data[0] |= number;
        data[1] = address >> 8;
        data[2] = address;
        header  = 3;
    }
    else if (apci == 0x1FB || apci == 0x1FD)
    {
        data[1] = number;
        data[2] = address >> 16;
        data[3] = address >> 8;
        data[4] = address;
        header  = 5;
    }
    else
    {
        bool user = apci == 0x2C0 || apci == 0x2C2;
        data[1] = user ? (uint8_t)(((address >> 12) & 0xF0) | number) : number;
        data[2] = address >> 8;
        data[3] = address;
        header  = 4;
    }

    Result actual = check(apci, data, header + sent, SIZE);
    printf("%s %s\n", actual == expected ? "ok   " : "FAIL ", name);
    if (actual != expected) failures++;
}

int main()
{
    // What ETS and sb-project do in a download.
    expect("A_Memory_Read 12 octets", 0x200, 12, 0x0100, 0, ACCEPTED);
    expect("A_Memory_Write 12 octets", 0x280, 12, 0x3000, 12, ACCEPTED);
    expect("A_Memory_Write up to the end", 0x280, 12, 0x3FF4, 12, ACCEPTED);
    expect("A_FilterTable_Read 11 octets", 0x3C1, 11, 0x0200, 0, ACCEPTED);
    expect("A_FilterTable_Write 11 octets", 0x3C3, 11, 0x0200, 11, ACCEPTED);
    expect("A_FilterTable_Write last octet", 0x3C3, 1, 0x21FF, 1, ACCEPTED);
    expect("A_MemoryExtended_Write 248 octets", 0x1FB, 248, 0x1000, 248, ACCEPTED);
    expect("A_MemoryExtended_Read", 0x1FD, 10, 0x3FF6, 0, ACCEPTED);
    expect("A_UserMemory_Write", 0x2C2, 11, 0x1000, 11, ACCEPTED);

    // Behind the memory.
    expect("A_Memory_Write at the end", 0x280, 12, 0x3FF5, 12, ADDRESS_VOID);
    expect("A_Memory_Write 4000h", 0x280, 1, 0x4000, 1, ADDRESS_VOID);
    expect("A_Memory_Read FFFFh", 0x200, 63, 0xFFFF, 0, ADDRESS_VOID);
    expect("A_UserMemory_Read F0000h", 0x2C0, 1, 0xF0000, 0, ADDRESS_VOID);
    expect("A_UserMemory_Write 10000h", 0x2C2, 1, 0x10000, 1, ADDRESS_VOID);
    expect("A_RouterMemory_Write 4000h", 0x3CA, 1, 0x4000, 1, ADDRESS_VOID);
    expect("A_MemoryExtended_Write FFFFFFh", 0x1FB, 10, 0xFFFFFF, 10, ADDRESS_VOID);
    expect("A_MemoryExtended_Read 4000h", 0x1FD, 1, 0x4000, 0, ADDRESS_VOID);

    // The filter table services reach the filter table only.
    expect("A_FilterTable_Write 01FFh", 0x3C3, 2, 0x01FF, 2, ADDRESS_VOID);
    expect("A_FilterTable_Write across the end", 0x3C3, 2, 0x21FF, 2, ADDRESS_VOID);
    expect("A_FilterTable_Read 2200h", 0x3C1, 1, 0x2200, 0, ADDRESS_VOID);

    // Number of octets.
    expect("A_Memory_Write announces more than it sends", 0x280, 12, 0x0100, 11, DATA_VOID);
    expect("A_FilterTable_Write announces 200, sends 1", 0x3C3, 200, 0x0200, 1, DATA_VOID);
    expect("A_MemoryExtended_Write announces 255, sends 0", 0x1FB, 255, 0x0100, 0, DATA_VOID);
    expect("A_Memory_Read of nothing", 0x200, 0, 0x0100, 0, DATA_VOID);
    expect("A_MemoryExtended_Read, answer too long", 0x1FD, 249, 0x0100, 0, TOO_LONG);
    expect("A_FilterTable_Read, answer too long", 0x3C1, 250, 0x0200, 0, TOO_LONG);

    uint8_t shortFrame[1] = {0x8C};
    bool    ok = check(0x280, shortFrame, 1, SIZE) == DATA_VOID;
    printf("%s A_Memory_Write without an address\n", ok ? "ok   " : "FAIL ");
    if (!ok) failures++;

    // Everything else passes.
    expect("A_FilterTable_Open", 0x3C0, 0, 0, 0, ACCEPTED);
    expect("A_PropertyValue_Read", 0x3D5, 0, 0xFFFF, 0, ACCEPTED);
    expect("A_Restart", 0x380, 0, 0xFFFF, 0, ACCEPTED);

    printf("\n%s: %d failure(s)\n", failures ? "FAILED" : "PASSED", failures);
    return failures ? 1 : 0;
}
