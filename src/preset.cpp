/*
 *  preset.cpp - Settings that come with the firmware over USB.
 */

#include <Arduino.h>

#include <esp_partition.h>
#include <esp_rom_crc.h>

#include <memory>

#include "auth.h"
#include "hw_config.h"
#include "log_buffer.h"
#include "net_manager.h"
#include "preset.h"
#include "status_led.h"

namespace
{
struct Header
{
    char     magic[8];
    uint32_t length;
    uint32_t crc;
};

bool applyOne(const String& key, const String& value, String& error)
{
    int    tab    = value.indexOf('\t');
    String first  = tab < 0 ? value : value.substring(0, tab);
    String second = tab < 0 ? String() : value.substring(tab + 1);

    if (key == "hwconfig")
    {
        if (!hwConfig.applyJson(value, error)) return false;
        // Nothing uses a pin yet, so it can take effect at once.
        hwConfig.begin();
        return true;
    }
    if (key == "login")
    {
        return Auth::set(first, second, error);
    }
    if (key == "name")
    {
        error = "only letters, digits and hyphens, 31 at most";
        return netManager.setDeviceName(value);
    }
    if (key == "wifi")
    {
        error = "network name not 1 to 32 characters, or no room to store it";
        return netManager.storeCredentials(first, second);
    }
    if (key == "led_brightness")
    {
        statusLed.brightness((uint8_t)constrain(value.toInt(), 1, 100));
        return true;
    }
    if (key == "led_heartbeat")
    {
        statusLed.heartbeat(value == "1");
        return true;
    }

    error = "unknown to this firmware";
    return false;
}
} // namespace

void presetApply()
{
    const esp_partition_t* part = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, (esp_partition_subtype_t)0x41, "preset");
    Header head;

    if (part == nullptr || esp_partition_read(part, 0, &head, sizeof(head)) != ESP_OK ||
        memcmp(head.magic, "SBIPSET1", sizeof(head.magic)) != 0)
    {
        return;
    }

    std::unique_ptr<char[]> text;
    if (head.length <= part->size - sizeof(head))
    {
        text.reset(new (std::nothrow) char[head.length]);
    }

    bool whole = text &&
        esp_partition_read(part, sizeof(head), text.get(), head.length) == ESP_OK &&
        esp_rom_crc32_le(0, (const uint8_t*)text.get(), head.length) == head.crc;

    // Before they are applied: there are passwords in it, and if one of the
    // settings crashes the device, it does so only once.
    esp_partition_erase_range(part, 0, part->size);

    if (!whole)
    {
        sysLog.println("Preset: damaged, ignored");
        return;
    }

    unsigned    all = 0, applied = 0;
    const char* at  = text.get();
    const char* end = at + head.length;

    while (at < end)
    {
        const char* eol = (const char*)memchr(at, '\n', end - at);
        if (eol == nullptr) eol = end;
        const char* equals = (const char*)memchr(at, '=', eol - at);

        if (equals != nullptr)
        {
            String key(at, equals - at);
            String value(equals + 1, eol - equals - 1);
            String error;

            // The key only. What it is set to may be a password.
            all++;
            if (applyOne(key, value, error))
            {
                applied++;
                sysLog.printf("Preset: %s applied\n", key.c_str());
            }
            else
            {
                sysLog.printf("Preset: %s refused - %s\n", key.c_str(), error.c_str());
            }
        }
        at = eol + 1;
    }
    sysLog.printf("Preset: %u of %u applied\n", applied, all);
}
