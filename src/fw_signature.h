/*
 *  fw_signature.h - Was this firmware image signed by whoever releases it?
 *
 *  The checksum in the manifest only tells that an image arrived the way it
 *  was sent. Who can replace the image can replace the checksum with it, and
 *  the online update does not check the certificate of the server either. The
 *  signature settles that: it is made on the computer that builds the release
 *  (scripts/release.py), with a key that stays there or on a smart card.
 */
#pragma once

#include <Arduino.h>
#include <stdint.h>

#include "fw_hash.h"
#include "fw_trailer.h"

class FwSignature
{
public:
    enum Result
    {
        MISSING, ///< nothing behind the image
        WRONG,   ///< a key we do not know, or the image has been changed
        REVOKED, ///< by one of our keys, but that is not to be trusted any more
        VALID
    };

    void begin();

    /** Feed the next block of the file, trailer included. */
    void update(const uint8_t* data, size_t length);

    /** Check the signature. Once per begin(), after the last block. */
    Result finish();

    /** Version the signature vouches for, empty unless finish() said VALID. */
    const String& version() const { return _version; }

    /** Name of the key that signed, for VALID and REVOKED. */
    const String& signer() const { return _signer; }

private:
    FwHash    _hash;
    FwTrailer _trailer;
    String    _version;
    String    _signer;
};
