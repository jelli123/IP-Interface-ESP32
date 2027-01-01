/*
 *  status_led.cpp - Status LEDs, plain GPIO and addressable chains.
 */

#include <Arduino.h>
#include <Preferences.h>
#include <Update.h>
#include <esp_heap_caps.h>
#include <soc/soc_caps.h>

#include "ets_access.h"
#include "hw_config.h"
#include "knx_link.h"
#include "lpc_isp.h"
#include "net_manager.h"
#include "ota_service.h"
#include "status_led.h"

#include "log_buffer.h"
StatusLed statusLed;

static Preferences ledPrefs;
static const char* LED_NS    = "sbip-led";
static const char* KEY_BEAT  = "beat";
static const char* KEY_BRIGHT = "bright";

/*
 * PWM for the plain LEDs.
 *
 * 5 kHz is well above anything the eye can follow and low enough that the
 * 10 bit resolution stays available on every chip in the family. Any GPIO
 * that can be an output can carry it - the matrix routes LEDC to the pin, so
 * there is no fixed pin list. What is limited is the number of channels
 * (SOC_LEDC_CHANNEL_NUM: 6 on C3 and C6, 8 on S2 and S3, 16 on the classic
 * ESP32), and one is used per dimmed LED.
 */
static const uint32_t PWM_HZ   = 5000;
static const uint8_t  PWM_BITS = 10;
static const uint16_t PWM_MAX  = (1 << PWM_BITS) - 1;

/*
 * RMT resolution. One tick is 0.1 us, which is what the WS2812 family needs:
 * its bits are 1.25 us long and told apart by how long the line stays high.
 */
static const uint32_t RMT_HZ     = 10000000;
static const uint16_t BIT_PERIOD = 12; //!< 1.25 us in ticks

/** All there is for one chain, less the symbol that ends a transmission. */
static const uint16_t RMT_ROOM = SOC_RMT_TX_CANDIDATES_PER_GROUP * RMT_SYMBOLS_PER_CHANNEL_BLOCK - 1;

/** Longest pause in one symbol, in ticks: two halves of 15 bit. */
static const uint32_t RMT_PAUSE = 2 * 32767;

/** How far bridge() looks ahead. */
static const uint32_t BRIDGE_MS = 400;

/** What the updater erases at a time. */
static const size_t ERASE_BLOCK = 0x10000;

/** Flash length and how far apart the flashes are. */
static const uint32_t FLASH_PERIOD_MS = 2000;
static const uint32_t FLASH_ON_MS     = 40;

/*
 * Palette at full scale. What actually reaches the LED is scaled by the
 * brightness setting, so the profile stays the same whether the device sits
 * in a dark cabinet or a bright room.
 */
static const uint8_t L = 255;

/** Palette, indexed by HwLedColour. */
static const uint8_t PALETTE[HW_COL_COUNT][3] = {
    { L, 0, 0 }, // red
    { 0, L, 0 }, // green
    { 0, 0, L }, // blue
    { L, L, 0 }, // yellow
    { 0, L, L }, // cyan
    { L, 0, L }, // magenta
    { L, L, L }, // white
    { L, 90, 0 }, // orange - red with just enough green to read as amber
};

/*
 * RMT memory for a chain.
 *
 * One block holds 48 symbols, two LEDs. The rest of a longer chain is filled
 * in by an interrupt while the frame goes out, and that interrupt has to wait
 * as long as the flash is being written. The LEDs from the third on would
 * then show what the first two were sent - just while they indicate a
 * firmware update. So a chain gets all the blocks. What its frame does not
 * need, bridge() fills with the frames to come.
 *
 * Only a chain on its own: the blocks are those of the other channels.
 */
static bool beginRmt(int8_t pin, bool alone)
{
    uint16_t blocks = alone ? SOC_RMT_TX_CANDIDATES_PER_GROUP : 1;

    return rmtInit(pin, RMT_TX_MODE, (rmt_reserve_memsize_t)blocks, RMT_HZ);
}

int8_t StatusLed::chainFor(int8_t pin) const
{
    for (uint8_t i = 0; i < _chainCount; i++)
    {
        if (_chains[i].pin == pin) return (int8_t)i;
    }
    return -1;
}

void StatusLed::begin()
{
    const HwProfile& hw = hwConfig.active();

    _ledCount     = hw.ledCount;
    _hasHeartbeat = hw.usesCondition(HW_COND_HEARTBEAT);

    if (ledPrefs.begin(LED_NS, false))
    {
        _heartbeat  = ledPrefs.getBool(KEY_BEAT, false);
        _brightness = ledPrefs.getUChar(KEY_BRIGHT, _brightness);
        ledPrefs.end();
    }

    if (_brightness < 1)   _brightness = 1;
    if (_brightness > 100) _brightness = 100;

    uint8_t dimmed = 0;

    for (uint8_t i = 0; i < hw.ledCount && i < HW_MAX_LEDS; i++)
    {
        const HwLed& led = hw.leds[i];

        if (led.kind == HW_LED_PLAIN)
        {
            // One LEDC channel per LED. Beyond what the chip has, fall back
            // to plain on/off rather than refusing the profile - an
            // indicator at full brightness still works.
            if (dimmed < SOC_LEDC_CHANNEL_NUM && ledcAttach(led.pin, PWM_HZ, PWM_BITS))
            {
                _dimmable[i] = true;
                dimmed++;
                ledcWrite(led.pin, led.activeLow ? PWM_MAX : 0);
            }
            else
            {
                sysLog.printf("LED %s: no PWM channel, driven on/off\n", led.name);
                pinMode(led.pin, OUTPUT);
                digitalWrite(led.pin, led.activeLow ? HIGH : LOW);
            }
            continue;
        }

        // Group addressable LEDs by data pin: rows that share a pin are
        // positions on one physical chain and must be sent together.
        int8_t at = chainFor(led.pin);

        if (at < 0)
        {
            if (_chainCount >= MAX_CHAINS)
            {
                sysLog.printf("LED %s: no free RMT chain, ignored\n", led.name);
                continue;
            }
            at = (int8_t)_chainCount++;
            _chains[at].pin  = led.pin;
            _chains[at].type = led.rgbType;
        }

        if (led.rgbIndex >= _chains[at].length)
        {
            _chains[at].length = (uint8_t)(led.rgbIndex + 1);
        }
    }

    for (uint8_t i = 0; i < _chainCount; i++)
    {
        Chain& c = _chains[i];

        c.colours = (uint8_t*)calloc((size_t)c.length * 3, 1);
        if (c.colours == nullptr || !beginRmt(c.pin, _chainCount == 1))
        {
            sysLog.printf("RGB chain on GPIO %d: setup failed\n", c.pin);
            free(c.colours);
            c.colours = nullptr;
            c.length  = 0;
            continue;
        }

        sysLog.printf("RGB chain: %u x %s on GPIO %d\n", (unsigned)c.length,
                      (c.type == HW_RGB_SK6812) ? "SK6812" : "WS2812", c.pin);

        /*
         * Positions nobody claimed are sent black, because the chain has to
         * be clocked out as one frame. That is correct for a strip where only
         * some LEDs are used - and a trap for the far more common case of a
         * single LED that was given position 1 by accident: the one chip that
         * exists then receives the black of position 0 and stays dark.
         */
        for (uint8_t pos = 0; pos < c.length; pos++)
        {
            bool claimed = false;

            for (uint8_t j = 0; j < hw.ledCount && j < HW_MAX_LEDS; j++)
            {
                if (hw.leds[j].kind == HW_LED_RGB && hw.leds[j].pin == c.pin &&
                    hw.leds[j].rgbIndex == pos)
                {
                    claimed = true;
                    break;
                }
            }

            if (!claimed)
            {
                // Counted from 1 here, like the dashboard shows it.
                sysLog.printf("RGB chain on GPIO %d: position %u has no LED row "
                              "and stays dark\n", c.pin, (unsigned)(pos + 1));
            }
        }

        // A chain powers up in a random state often enough to be worth
        // clearing before anything else writes to it.
        c.dirty = true;
    }

    flush();

    // It reports each sector it has written. The first one of the next block
    // erases that, some 30 ms later.
    Update.onProgress([](size_t written, size_t) {
        if (written % ERASE_BLOCK == 0) statusLed.bridge();
    });

    sysLog.printf("LEDs: %u configured, %u states, heartbeat %s\n",
                  (unsigned)_ledCount, (unsigned)hw.ledAssignCount,
                  _hasHeartbeat ? (_heartbeat ? "on" : "off") : "unassigned");
}

void StatusLed::heartbeat(bool enable)
{
    _heartbeat = enable;

    if (ledPrefs.begin(LED_NS, false))
    {
        ledPrefs.putBool(KEY_BEAT, enable);
        ledPrefs.end();
    }
}

void StatusLed::brightness(uint8_t percent)
{
    if (percent < 1)   percent = 1;
    if (percent > 100) percent = 100;

    _brightness = percent;

    if (ledPrefs.begin(LED_NS, false))
    {
        ledPrefs.putUChar(KEY_BRIGHT, percent);
        ledPrefs.end();
    }

    // The next loop() repaints anyway, but an addressable chain only gets a
    // new frame when a colour actually changes - so force one.
    for (uint8_t i = 0; i < _chainCount; i++)
    {
        if (_chains[i].colours != nullptr) _chains[i].dirty = true;
    }
}

void StatusLed::reload()
{
    _hasHeartbeat = hwConfig.active().usesCondition(HW_COND_HEARTBEAT);
}

bool StatusLed::conditionHolds(uint8_t condition) const
{
    switch (condition)
    {
    case HW_COND_PROG_MODE: return knxLink.progMode();
    case HW_COND_AP_MODE:   return netManager.isApMode();
    case HW_COND_TP_DOWN:   return !knxLink.tpConnected();
    case HW_COND_ONLINE:    return netManager.isOnline() && knxLink.tpConnected();
    case HW_COND_OFFLINE:   return !netManager.isOnline() && !netManager.isApMode();
    case HW_COND_HEARTBEAT: return _heartbeat;
    case HW_COND_ROUTE_ALL: return knxLink.routeUnfiltered();
    case HW_COND_ETS_UNLOCKED: return etsAccess.unlocked();
    case HW_COND_ETS_TP:       return etsAccess.effective() & EtsAccess::ALLOW_TP;
    case HW_COND_ETS_NET:      return etsAccess.effective() & EtsAccess::ALLOW_NET;
    case HW_COND_ETS_LOCKED:   return etsAccess.effective() == 0;
    case HW_COND_FLASHING:     return OtaService::writing() || lpcIsp.flashing();
    default:                return false;
    }
}

bool StatusLed::patternOn(uint8_t pattern, uint32_t now)
{
    uint32_t phase = now % 1000;

    switch (pattern)
    {
    case HW_PAT_STEADY:     return true;
    case HW_PAT_BLINK_SLOW: return phase < 500;
    case HW_PAT_BLINK_FAST: return (now % 200) < 100;
    case HW_PAT_DOUBLE:     return (phase < 100) || (phase > 200 && phase < 300);
    case HW_PAT_FLASH:      return (now % FLASH_PERIOD_MS) < FLASH_ON_MS;
    default:                return false;
    }
}

/*
 * Per LED, the first assignment whose condition holds.
 *
 * The list order is the priority, which is the whole user facing model: a row
 * further up hides everything below it for that LED. No implicit ranking
 * between "functions" - what the user sees is what they arranged.
 */
const HwLedAssignment* StatusLed::assigned(uint8_t led) const
{
    const HwProfile& hw = hwConfig.active();

    for (uint8_t j = 0; j < hw.ledAssignCount && j < HW_MAX_LED_ASSIGN; j++)
    {
        const HwLedAssignment& a = hw.ledAssign[j];

        if (strncmp(a.target, hw.leds[led].name, HW_NAME_MAX + 1) == 0 &&
            conditionHolds(a.condition))
        {
            return &a;
        }
    }
    return nullptr;
}

void StatusLed::show(uint8_t led, const HwLedAssignment* what, uint32_t now)
{
    if (what != nullptr && what->colour < HW_COL_COUNT && patternOn(what->pattern, now))
    {
        const uint8_t* colour = PALETTE[what->colour];
        paint((int8_t)led, colour[0], colour[1], colour[2]);
    }
    else
    {
        paint((int8_t)led, 0, 0, 0);
    }
}

void StatusLed::loop()
{
    std::lock_guard<std::mutex> lock(_mutex);

    if (_bridging)
    {
        if (!rmtTransmitCompleted(_chains[0].pin)) return;
        _bridging = false;
    }

    const HwProfile& hw  = hwConfig.active();
    uint32_t         now = millis();

    for (uint8_t i = 0; i < hw.ledCount && i < HW_MAX_LEDS; i++)
    {
        show(i, assigned(i), now);
    }

    flush();
}

/*
 * Set one LED's colour.
 *
 * A plain LED has no colour, so anything non-black turns it on. That keeps
 * the callers above free of special cases: they describe what should be
 * visible, not how the hardware achieves it.
 */
void StatusLed::paint(int8_t led, uint8_t red, uint8_t green, uint8_t blue)
{
    const HwProfile& hw = hwConfig.active();

    if (led < 0 || (uint8_t)led >= hw.ledCount || (uint8_t)led >= HW_MAX_LEDS)
    {
        return;
    }

    const HwLed& l = hw.leds[led];

    if (l.kind == HW_LED_PLAIN)
    {
        if (_dimmable[led])
        {
            // Brightest channel decides: a colour is meaningless here, but
            // "how bright was it meant to be" still is.
            uint16_t peak = red;
            if (green > peak) peak = green;
            if (blue > peak)  peak = blue;

            uint32_t duty = (uint32_t)peak * PWM_MAX * _brightness / (255 * 100);
            ledcWrite(l.pin, l.activeLow ? (PWM_MAX - duty) : duty);
        }
        else
        {
            bool on = (red | green | blue) != 0;
            digitalWrite(l.pin, (on != l.activeLow) ? HIGH : LOW);
        }
        return;
    }

    // Scaled here rather than in the palette, so the stored profile stays
    // independent of how bright this particular installation wants to be.
    red   = (uint8_t)((uint16_t)red * _brightness / 100);
    green = (uint8_t)((uint16_t)green * _brightness / 100);
    blue  = (uint8_t)((uint16_t)blue * _brightness / 100);

    int8_t at = chainFor(l.pin);
    if (at < 0 || _chains[at].colours == nullptr || l.rgbIndex >= _chains[at].length)
    {
        return;
    }

    uint8_t* px = &_chains[at].colours[(size_t)l.rgbIndex * 3];

    if (px[0] == green && px[1] == red && px[2] == blue)
    {
        return; // unchanged, no need to re-clock the chain
    }

    px[0] = green;
    px[1] = red;
    px[2] = blue;
    _chains[at].dirty = true;
}

void StatusLed::flush()
{
    for (uint8_t i = 0; i < _chainCount; i++)
    {
        if (_chains[i].dirty && _chains[i].colours != nullptr)
        {
            writeChain(_chains[i]);
            _chains[i].dirty = false;
        }
    }
}

/** The bits of a chain, as RMT symbols. @return how many */
uint16_t StatusLed::encode(const Chain& chain, rmt_data_t* data)
{
    // Both chips read green first. The difference is how long a bit stays
    // high; each family is happier with its own timing even though the
    // tolerances overlap.
    const uint16_t zeroHigh = (chain.type == HW_RGB_SK6812) ? 3 : 4;
    const uint16_t oneHigh  = (chain.type == HW_RGB_SK6812) ? 6 : 8;

    uint16_t index = 0;

    for (uint16_t byte = 0; byte < (uint16_t)chain.length * 3; byte++)
    {
        for (int8_t bit = 7; bit >= 0; bit--)
        {
            bool     one  = (chain.colours[byte] >> bit) & 0x01;
            uint16_t high = one ? oneHigh : zeroHigh;

            data[index].level0    = 1;
            data[index].duration0 = high;
            data[index].level1    = 0;
            data[index].duration1 = BIT_PERIOD - high;
            index++;
        }
    }
    return index;
}

/*
 * One RMT transaction for the whole chain.
 *
 * Sending 24 bits per LED in separate transactions would paint the first LED
 * over and over, because the gap between two transactions is longer than the
 * reset time that tells the chain a new frame has started.
 */
void StatusLed::writeChain(Chain& chain)
{
    const uint16_t symbols = (uint16_t)chain.length * 24;

    // Internal RAM on purpose: the RMT driver reads this from an interrupt,
    // and PSRAM is unreachable whenever the flash cache is off.
    rmt_data_t* data = (rmt_data_t*)heap_caps_malloc(
        (size_t)symbols * sizeof(rmt_data_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);

    if (data == nullptr)
    {
        return;
    }

    encode(chain, data);
    rmtWrite(chain.pin, data, symbols, RMT_WAIT_FOR_EVER);
    free(data);
}

/*
 * The frames to come, with the pauses between them, in one transaction.
 *
 * It has to fit into the memory of the RMT as a whole, for the reason given at
 * beginRmt(). A single LED that blinks fast gets four changes in there, a
 * chain of four just the next one. What does not fit is late, as all of it
 * used to be. Plain LEDs have no such memory and are not covered.
 */
void StatusLed::bridge()
{
    static rmt_data_t ahead[RMT_ROOM];

    std::lock_guard<std::mutex> lock(_mutex);

    if (_bridging || _chainCount != 1 || _chains[0].colours == nullptr) return;

    const HwProfile&       hw    = hwConfig.active();
    Chain&                 chain = _chains[0];
    const HwLedAssignment* what[HW_MAX_LEDS] = {nullptr};

    for (uint8_t i = 0; i < hw.ledCount && i < HW_MAX_LEDS; i++) what[i] = assigned(i);

    const uint32_t start = millis();
    uint32_t       last  = start;
    uint16_t       used  = 0;

    for (uint32_t now = start + 1; now <= start + BRIDGE_MS; now++)
    {
        for (uint8_t i = 0; i < hw.ledCount && i < HW_MAX_LEDS; i++)
        {
            if (hw.leds[i].kind == HW_LED_RGB) show(i, what[i], now);
        }
        if (!chain.dirty) continue;

        uint32_t pause   = (now - last) * (RMT_HZ / 1000);
        uint16_t symbols = (uint16_t)((pause + RMT_PAUSE - 1) / RMT_PAUSE);

        // Stays dirty, so the next loop() sends it.
        if (used + symbols + chain.length * 24 > RMT_ROOM) break;

        for (uint16_t i = 0; i < symbols; i++)
        {
            ahead[used].level0    = 0;
            ahead[used].duration0 = pause / symbols / 2;
            ahead[used].level1    = 0;
            ahead[used].duration1 = pause / symbols / 2;
            used++;
        }
        used += encode(chain, &ahead[used]);

        chain.dirty = false;
        last        = now;
    }

    if (used == 0) return;

    _bridging = rmtWriteAsync(chain.pin, ahead, used);
    if (!_bridging) chain.dirty = true;
}
