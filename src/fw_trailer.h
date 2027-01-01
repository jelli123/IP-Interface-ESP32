/*
 *  fw_trailer.h - What scripts/release.py puts behind a firmware image.
 *
 *      image | "SBIPSIG1" | version | signature
 *                 8 octets      16         256
 *
 *  The signature covers everything in front of it, the version included:
 *  otherwise an old image could be offered as a new one. Which kind it is
 *  depends on the key, over SHA-256 both:
 *
 *    - ECDSA P-256 from a key file. DER encoded, which takes up to 72 octets
 *      and carries its own length. The rest of the field is zeros.
 *    - RSA-2048 with PKCS#1 v1.5 from a smart card, which fills the field.
 *
 *  The rest of the version is zeros as well.
 *
 *  The boot loader takes the length of an image from its header and does not
 *  look at what follows.
 *
 *  No Arduino in here, test/fw_trailer_test.cpp runs on the PC.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>

class FwTrailer
{
public:
    static const size_t MAGIC     = 8;
    static const size_t VERSION   = 16;
    static const size_t SIGNATURE = 256;
    static const size_t LENGTH    = MAGIC + VERSION + SIGNATURE;

    /** The part of the trailer that is signed along with the image. */
    static const size_t SIGNED = MAGIC + VERSION;

    /** The longest ECDSA signature over P-256. */
    static const size_t DER = 72;

    void begin() { _held = 0; }

    /**
     * Take the next block of the file.
     *
     * Where the file ends is only known afterwards, so its last octets are
     * always held back. Everything before them goes to sink(data, length).
     */
    template <typename Sink>
    void update(const uint8_t* data, size_t length, Sink sink)
    {
        if (length >= LENGTH)
        {
            if (_held > 0) sink(_tail, _held);
            if (length > LENGTH) sink(data, length - LENGTH);

            memcpy(_tail, data + length - LENGTH, LENGTH);
            _held = LENGTH;
            return;
        }

        if (_held + length > LENGTH)
        {
            size_t out = _held + length - LENGTH;

            sink(_tail, out);
            memmove(_tail, _tail + out, _held - out);
            _held -= out;
        }

        if (length > 0) memcpy(_tail + _held, data, length);
        _held += length;
    }

    /** Whether the file ends in a trailer. Says nothing about its worth. */
    bool present() const
    {
        return _held == LENGTH && memcmp(_tail, "SBIPSIG1", MAGIC) == 0;
    }

    /** The last octets of the file, SIGNED of them belong to the signed part. */
    const uint8_t* data() const { return _tail; }

    /** @return the version, nullptr if the field holds anything else */
    const char* version() const
    {
        const char* text = (const char*)_tail + MAGIC;

        if (!present() || text[0] == '\0') return nullptr;

        for (size_t i = 0; i < VERSION; i++)
        {
            if (text[i] == '\0') return text;
            if (text[i] != '.' && (text[i] < '0' || text[i] > '9')) return nullptr;
        }
        return nullptr; // not terminated
    }

    const uint8_t* signature() const { return _tail + SIGNED; }

    /** Length of an ECDSA signature, 0 if there is no DER sequence that fits. */
    size_t derLength() const
    {
        const uint8_t* der = signature();

        if (!present() || der[0] != 0x30 || der[1] > DER - 2) return 0;
        return (size_t)der[1] + 2;
    }

private:
    uint8_t _tail[LENGTH] = {0};
    size_t  _held         = 0;
};
