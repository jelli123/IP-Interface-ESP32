/*
 *  sd_card.cpp - Optional SD card on an SPI bus of its own.
 */

#include <diskio.h>
#include <driver/gpio.h>
#include <esp_vfs_fat.h>
#include <ff.h>
#include <sd_diskio.h>

#include "hw_config.h"
#include "sd_card.h"

#include "log_buffer.h"
SdCard sdCard;

/** How often the task looks after the card. */
static const uint32_t CHECK_MS = 5000;

/** How often a card that could not be mounted gets another try. */
static const uint32_t RETRY_MS = 60000;

/** Clock for talking to a card that is not initialised yet, as specified. */
static const uint32_t PROBE_HZ = 400000;

/** CMD0, GO_IDLE_STATE. The one command that needs its checksum in SPI mode. */
static const uint8_t CMD0[] = {0x40, 0x00, 0x00, 0x00, 0x00, 0x95};

/** Answer to CMD0: idle, no error. */
static const uint8_t R1_IDLE = 0x01;

/** Files that can be open at the same time. */
static const size_t MAX_FILES = 5;

/** What an SD card reads and writes at a time, whatever its size. */
static const uint32_t SECTOR_SIZE = 512;

static uint32_t toMib(uint64_t bytes)
{
    return (uint32_t)(bytes / (1024 * 1024));
}

void SdCard::begin()
{
    const HwProfile& hw = hwConfig.active();

    if (!hw.sdEnabled) return;

    _cs = hw.sdCsPin;
    _hz = (uint32_t)hw.sdSpiMhz * 1000000;

    pinMode(_cs, OUTPUT);
    digitalWrite(_cs, HIGH);

    if (!_spi.begin(hw.sdSckPin, hw.sdMisoPin, hw.sdMosiPin, -1))
    {
        _state = FAILED;
        sysLog.println("SD: could not start the SPI bus");
        return;
    }

    // Without a card, or without the board that carries the slot and its
    // pull-ups, nothing drives this line. Not pinMode(), that would take the
    // pin away from the bus.
    gpio_pullup_en((gpio_num_t)hw.sdMisoPin);

    _state = ABSENT;

    /*
     * At the priority of the idle task, sharing the time with it.
     *
     * A file system without a valid count of its free clusters makes FatFs
     * read the whole allocation table, which takes many seconds on a big
     * card. The SPI driver waits busily, so with any higher priority the idle
     * task of core 0 would starve and the task watchdog restart the device.
     */
    if (xTaskCreatePinnedToCore(task, "sd_card", 6144, this, tskIDLE_PRIORITY,
                                nullptr, 0) != pdPASS)
    {
        _state = FAILED;
        sysLog.println("SD: could not spawn the task");
    }
}

void SdCard::task(void* arg)
{
    SdCard* self = (SdCard*)arg;

    self->step();
    if (self->_state == ABSENT) sysLog.println("SD: no card");

    for (;;)
    {
        vTaskDelay(pdMS_TO_TICKS(CHECK_MS));
        self->step();
    }
}

void SdCard::step()
{
    if (_state == MOUNTED)
    {
        if (alive()) return;

        _state = ABSENT;
        release();
        sysLog.println("SD: card removed");
        return;
    }

    if (!answers())
    {
        if (_state != ABSENT) sysLog.println("SD: card removed");
        _state = ABSENT;
        return;
    }

    if (_state != ABSENT && (uint32_t)(millis() - _triedAt) < RETRY_MS) return;

    mount();
}

/*
 * Whether there is a card at all.
 *
 * Done by hand rather than by initialising the card and looking at the
 * result: without a card that takes 300 ms and prints errors, every time.
 */
bool SdCard::answers()
{
    uint8_t reply = 0xFF;

    _spi.beginTransaction(SPISettings(PROBE_HZ, MSBFIRST, SPI_MODE0));

    // A card wants at least 74 clocks with CS high after power-up.
    digitalWrite(_cs, HIGH);
    for (uint8_t i = 0; i < 10; i++) _spi.transfer(0xFF);

    digitalWrite(_cs, LOW);
    _spi.writeBytes(CMD0, sizeof(CMD0));

    // The answer comes within eight octets, its top bit is always zero.
    for (uint8_t i = 0; i < 9 && (reply & 0x80); i++) reply = _spi.transfer(0xFF);

    // The card lets go of MISO with the clock after CS, not with CS itself.
    digitalWrite(_cs, HIGH);
    _spi.transfer(0xFF);

    _spi.endTransaction();

    return reply == R1_IDLE;
}

/** Whether the mounted card is still there. One that was swapped is not. */
bool SdCard::alive()
{
    static uint8_t sector[512];
    return sd_read_raw(_drive, sector, 0);
}

/** "0:", the name of the card within FatFs. */
void SdCard::drivePath(char path[3]) const
{
    path[0] = (char)('0' + _drive);
    path[1] = ':';
    path[2] = '\0';
}

/*
 * Initialise the card and mount its file system.
 *
 * With the parts SD.begin() is made of, not with SD.begin() itself: when a
 * card has no FAT, that one frees the file system object first and has FatFs
 * unregister it afterwards, which writes into the freed memory. An exFAT
 * card would damage the heap that way with every attempt.
 *
 * @return MOUNTED, or why not. In that case release() has to follow.
 */
SdCard::State SdCard::open()
{
    _drive = sdcard_init((uint8_t)_cs, &_spi, (int)_hz);
    if (_drive == NO_DRIVE) return ERROR;

    if (disk_initialize(_drive) & STA_NOINIT) return ERROR;

    char   path[3];
    FATFS* fs = nullptr;
    drivePath(path);

    if (esp_vfs_fat_register(MOUNT_POINT, path, MAX_FILES, &fs) != ESP_OK) return ERROR;

    FRESULT result = f_mount(fs, path, 1);
    if (result == FR_NO_FILESYSTEM) return NO_FAT;

    DWORD clusters = 0;
    if (result != FR_OK || f_getfree(path, &clusters, &fs) != FR_OK) return ERROR;

    switch (sdcard_type(_drive))
    {
    case CARD_SDHC: _type = "SDHC"; break;
    case CARD_SD:   _type = "SD";   break;
    case CARD_MMC:  _type = "MMC";  break;
    default:        _type = "?";    break;
    }

    const uint64_t cluster = (uint64_t)fs->csize * SECTOR_SIZE;

    _sizeMib  = toMib((uint64_t)sdcard_num_sectors(_drive) * SECTOR_SIZE);
    _totalMib = toMib((fs->n_fatent - 2) * cluster);
    _freeMib  = toMib(clusters * cluster);
    return MOUNTED;
}

/** Undo open(), however far it got. FatFs has to let go before the memory. */
void SdCard::release()
{
    if (_drive == NO_DRIVE) return;

    char path[3];
    drivePath(path);

    f_mount(nullptr, path, 0);
    esp_vfs_fat_unregister_path(MOUNT_POINT);
    sdcard_uninit(_drive);
    _drive = NO_DRIVE;
}

void SdCard::mount()
{
    State before = _state;

    _triedAt = millis();
    State now = open();

    if (now != MOUNTED) release();
    _state = now;

    if (now == MOUNTED)
    {
        sysLog.printf("SD: %s card with %lu MiB mounted, %lu of %lu MiB free\n", _type,
                      (unsigned long)_sizeMib, (unsigned long)_freeMib,
                      (unsigned long)_totalMib);
    }
    else if (now != before) // not again with every retry
    {
        sysLog.println(now == NO_FAT
                           ? "SD: the card has no FAT file system - exFAT is not supported, "
                             "format it with FAT32"
                           : "SD: a card answers but does not work - check the wiring or "
                             "lower the clock in the hardware profile");
    }
}

String SdCard::statusJson() const
{
    static const char* const NAMES[] = {"disabled", "absent", "mounted", "no_fat",
                                        "error", "failed"};

    State state = _state;

    String j = "{\"state\":\"" + String(NAMES[state]) + "\"";
    if (state == MOUNTED)
    {
        j += ",\"type\":\"" + String(_type) + "\"";
        j += ",\"size_mib\":" + String(_sizeMib);
        j += ",\"total_mib\":" + String(_totalMib);
        j += ",\"free_mib\":" + String(_freeMib);
    }
    j += "}";
    return j;
}
