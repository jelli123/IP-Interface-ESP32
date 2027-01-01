/*
 *  firmware_keys.h - Public halves of the keys that sign the releases.
 *
 *  Written by scripts/release.py (--new-key, --revoke), not by hand: the
 *  script refuses a file that looks different from what it writes.
 *
 *  Every key in here may sign, except for the revoked ones. Those stay in the
 *  list with the day of their end, so that an image they signed is called by
 *  its name and none of them gets back in by mistake. As long as there is no
 *  key, no image counts as signed and the online update refuses them all.
 */
#pragma once

struct FirmwareKey
{
    const char* name;
    const char* revoked; ///< since when, nullptr for a key that is good
    const char* pem;
};

static const FirmwareKey FIRMWARE_KEYS[] = {
    { nullptr, nullptr, nullptr } // the end
};
