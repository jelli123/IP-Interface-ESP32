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
    { "MyCard jelli123 CodeSign", nullptr, R"(-----BEGIN PUBLIC KEY-----
MIIBIzANBgkqhkiG9w0BAQEFAAOCARAAMIIBCwKCAQEAio4e2peJRvkyiyX+BhaZ
MrakTgdkUPbJao8h2z/DPZIIOWcZsbi3TgJ8Sv+0mvqT7+ZQOw2Rhf2Ax8ZpEZuD
PYM2inzstzlvrYdkigXFDSdzhfqmK2jKPDFWpmR/MpAfuKgcZdJLI3UQ3WlmfPgo
qZ1saEiT0aoGruVBpUrtfFP7/j0jxuoPAjeoEufpcUpc6hIc9LOruspX2kWHlL0b
kUR4DXyc8ioxdaNH+0ASfYlXnl/zOGpn9RenvdJLCA/N34WJYuhTKg64I8YIleMT
rjZpbVPMJOaIV3yihtYGsFubMqpuIWmYo3BVtKMHqjk2306Ywq6wZtsCJI8mO8Yo
pwIEQAAAgQ==
-----END PUBLIC KEY-----
)" },
    { "jelli123 CodeSign", nullptr, R"(-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE78io5tHgFgAjSQSD6mtWkDlebv3h
wIp1whIg1pV4BjUMfnC7zV5skOY86gMhqjXrvwkOLFiMDz1IkS92aCALtA==
-----END PUBLIC KEY-----
)" },
    { nullptr, nullptr, nullptr } // the end
};
