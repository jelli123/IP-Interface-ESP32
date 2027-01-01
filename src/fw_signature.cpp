/*
 *  fw_signature.cpp - Was this firmware image signed by whoever releases it?
 */

#include <mbedtls/pk.h>

#include "firmware_key.h"
#include "fw_signature.h"
#include "log_buffer.h"

void FwSignature::begin()
{
    _hash.begin();
    _trailer.begin();
    _version = "";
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

    if (sizeof(FIRMWARE_PUBLIC_KEY) <= 1)
    {
        sysLog.println("OTA: this build knows no key to check a signature with");
        return WRONG;
    }

    mbedtls_pk_context key;
    mbedtls_pk_init(&key);

    // The length counts the terminator, that is how the parser tells PEM.
    int error = mbedtls_pk_parse_public_key(
        &key, (const unsigned char*)FIRMWARE_PUBLIC_KEY, sizeof(FIRMWARE_PUBLIC_KEY));

    if (error == 0)
    {
        error = mbedtls_pk_verify(&key, MBEDTLS_MD_SHA256,
                                  _hash.digest(), FwHash::DIGEST_LENGTH,
                                  _trailer.signature(), _trailer.signatureLength());
    }
    mbedtls_pk_free(&key);

    if (error != 0 || _trailer.version() == nullptr)
    {
        sysLog.printf("OTA: signature does not fit (-0x%04x)\n", (unsigned)-error);
        return WRONG;
    }

    _version = _trailer.version();
    sysLog.printf("OTA: signature ok, version %s\n", _version.c_str());
    return VALID;
}
