/*
 *  preset.h - Settings that come with the firmware over USB.
 *
 *  scripts/gui.py prepares a device: it writes the firmware and, into the
 *  partition "preset", what the device should know from its first start on.
 *  The device takes that over like input from the dashboard, with the same
 *  checks, and erases it. What is not in there keeps its value.
 *
 *      "SBIPSET1" | length | CRC-32 | text
 *       8 octets     4        4       one "key=value" a line
 *
 *  Numbers are little endian. Keys with two values have a tab between them:
 *
 *      hwconfig         hardware profile, the JSON of /api/hwconfig
 *      name             device name
 *      wifi             network name, password
 *      login            user, password for the dashboard
 *      led_brightness   percent
 *      led_heartbeat    0 or 1
 *
 *  The log tells what became of each of them, which is what gui.py waits for.
 */
#pragma once

/** Right after hwConfig.begin(), before anything reads its settings. */
void presetApply();
