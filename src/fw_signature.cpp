/*
 *  fw_signature.cpp - Was this firmware image signed by whoever releases it?
 */

#include <mbedtls/pk.h>

#include "firmware_keys.h"
#include "fw_signature.h"
#include "log_buffer.h"

/** Is this the key that made the signature? */
static bool madeWith(const FirmwareKey& key, const uint8_t* digest, const FwTrailer& trailer)
{
    mbedtls_pk_context pk;
    mbedtls_pk_init(&pk);

    // The length counts the terminator, that is how the parser tells PEM.
    int error = mbedtls_pk_parse_public_key(&pk, (const unsigned char*)key.pem,
                                            strlen(key.pem) + 1);
    if (error != 0)
    {
        sysLog.printf("OTA: key '%s' cannot be read (-0x%04x)\n", key.name, (unsigned)-error);
        mbedtls_pk_free(&pk);
        return false;
    }

    size_t length = mbedtls_pk_can_do(&pk, MBEDTLS_PK_RSA) ? mbedtls_pk_get_len(&pk)
                                                           : trailer.derLength();

    bool fits = length > 0 && length <= FwTrailer::SIGNATURE &&
                mbedtls_pk_verify(&pk, MBEDTLS_MD_SHA256, digest, FwHash::DIGEST_LENGTH,
                                  trailer.signature(), length) == 0;
    mbedtls_pk_free(&pk);
    return fits;
}

void FwSignature::begin()
{
    _hash.begin();
    _trailer.begin();
    _version = "";
    _signer  = "";
}

void FwSignature::update(const uint8_t* data, size_t length)
{
    _trailer.update(data, length, [this](const uint8_t* part, size_t size) {
        _hash.update(part, size);
    });
}

FwSignature::Result FwSignature::finish()
{
    if (!_trailer.present())
    {
        _hash.finish();
        return MISSING;
    }

    _hash.update(_trailer.data(), FwTrailer::SIGNED);
    _hash.finish();

    if (FIRMWARE_KEYS[0].name == nullptr)
    {
        sysLog.println("OTA: this build knows no key to check a signature with");
        return WRONG;
    }

    // The file does not say which key it was. There are only a few to try.
    for (const FirmwareKey* key = FIRMWARE_KEYS; key->name != nullptr; key++)
    {
        if (!madeWith(*key, _hash.digest(), _trailer)) continue;

        if (key->revoked != nullptr)
        {
            sysLog.printf("OTA: signed by '%s', a key revoked on %s\n", key->name, key->revoked);
            _signer = key->name;
            return REVOKED;
        }
        if (_trailer.version() == nullptr) break;

        _signer  = key->name;
        _version = _trailer.version();
        sysLog.printf("OTA: signature ok, version %s, signed by '%s'\n",
                      _version.c_str(), key->name);
        return VALID;
    }

    sysLog.println("OTA: the signature does not fit any key of this build");
    return WRONG;
}
