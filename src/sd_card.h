/*
 *  sd_card.h - Optional SD card on an SPI bus of its own.
 *
 *  Pins and on/off come from the hardware profile. The card is looked for
 *  while the device runs, so it can be inserted and removed at any time; the
 *  slot needs no card detect contact for that.
 *
 *  Mounted under MOUNT_POINT for whoever wants to use it. The firmware itself
 *  only reports what is there, it writes nothing.
 */
#pragma once

#include <Arduino.h>
#include <SPI.h>
#include <stdint.h>

class SdCard
{
public:
    enum State : uint8_t
    {
        UNUSED = 0,   //!< switched off in the hardware profile
        ABSENT,       //!< nothing answers
        MOUNTED,
        NO_FAT,       //!< the card works, but has no FAT file system
        ERROR,        //!< something answers, but does not work as a card
        FAILED        //!< bus or task could not be started
    };

    /** Where the files of a mounted card appear, for fopen() and the like. */
    static constexpr const char* MOUNT_POINT = "/sd";

    /**
     * Start looking for a card, if the hardware profile has a slot.
     *
     * Returns at once: everything that talks to the card happens in a task
     * of its own, because a slow or defective one can take seconds.
     */
    void begin();

    State state() const { return _state; }

    /** State, type and sizes as a JSON object, for /api/status. */
    String statusJson() const;

private:
    static const uint8_t NO_DRIVE = 0xFF;

    static void task(void* arg);
    void step();
    bool answers();
    bool alive();
    void mount();
    State open();
    void release();
    void drivePath(char path[3]) const;

    SPIClass _spi{HSPI}; //!< SPI3, the W5500 sits on SPI2

    // Copied at startup, the profile can be replaced while the task runs.
    int8_t   _cs = -1;
    uint32_t _hz = 0;

    uint8_t  _drive   = NO_DRIVE; //!< number FatFs knows the card by
    uint32_t _triedAt = 0;        //!< last attempt to mount

    /*
     * Written by the task, read by the web server without a lock. All of them
     * are single words, and the state is written last.
     */
    volatile State    _state    = UNUSED;
    const char* volatile _type  = "";
    volatile uint32_t _sizeMib  = 0; //!< the card
    volatile uint32_t _totalMib = 0; //!< the file system
    volatile uint32_t _freeMib  = 0;
};

extern SdCard sdCard;
