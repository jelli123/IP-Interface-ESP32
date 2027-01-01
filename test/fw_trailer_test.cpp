/*
 *  fw_trailer_test.cpp - Host test of what is split off a firmware file.
 *
 *  The file arrives in blocks of any size. Whatever they are, the signed part
 *  has to come out complete and in order, and nothing of the signature with it.
 */

#include <stdio.h>
#include <string>

#include "fw_trailer.h"

static int failures = 0;

static void expect(const char* name, bool ok)
{
    printf("%s %s\n", ok ? "ok   " : "FAIL ", name);
    if (!ok) failures++;
}

/** Feed the file in blocks. @return what went into the digest */
static std::string feed(FwTrailer& trailer, const std::string& file, size_t block)
{
    std::string out;

    trailer.begin();
    for (size_t at = 0; at < file.size(); at += block)
    {
        std::string part = file.substr(at, block);
        trailer.update((const uint8_t*)part.data(), part.size(),
                       [&](const uint8_t* data, size_t length) {
                           out.append((const char*)data, length);
                       });
    }
    if (trailer.present()) out.append((const char*)trailer.data(), FwTrailer::SIGNED);
    return out;
}

static std::string padded(std::string text, size_t length)
{
    text.resize(length, '\0');
    return text;
}

static std::string trailerOf(const std::string& version, const std::string& der)
{
    return "SBIPSIG1" + padded(version, FwTrailer::VERSION) + padded(der, FwTrailer::SIGNATURE);
}

int main()
{
    std::string image;
    for (size_t i = 0; i < 5000; i++) image += (char)(i * 31 + i / 256);

    // 30 46 ...: 72 octets, the longest there is. 30 44 ...: 70, the usual.
    const std::string longest = "\x30\x46" + std::string(70, 'x');
    const std::string usual   = "\x30\x44" + std::string(68, 'x');

    FwTrailer trailer;

    bool split = true, read = true, bare = true;
    for (size_t block = 1; block <= 5200; block++)
    {
        std::string file = image + trailerOf("0.4.0", longest);

        split = split && feed(trailer, file, block) == file.substr(0, file.size() - FwTrailer::SIGNATURE);
        read  = read && trailer.version() != nullptr && std::string(trailer.version()) == "0.4.0" &&
               trailer.signatureLength() == 72 &&
               memcmp(trailer.signature(), longest.data(), 72) == 0;

        feed(trailer, image, block);
        bare = bare && !trailer.present() && trailer.version() == nullptr &&
               trailer.signatureLength() == 0;
    }
    expect("signed part, blocks of 1 to 5200 octets", split);
    expect("version and signature, blocks of 1 to 5200 octets", read);
    expect("image without a trailer", bare);

    feed(trailer, image + trailerOf("0.4.0", usual), 2048);
    expect("signature of 70 octets", trailer.signatureLength() == 70);

    feed(trailer, trailerOf("0.4.0", usual), 7);
    expect("trailer and nothing else", trailer.present());

    feed(trailer, trailerOf("0.4.0", usual).substr(1), 2048);
    expect("file shorter than a trailer", !trailer.present());

    feed(trailer, "", 1);
    expect("empty file", !trailer.present());

    feed(trailer, image + trailerOf("0.4.0", usual) + "\n", 2048);
    expect("something behind the trailer", !trailer.present());

    // What a field holds is only trusted after the signature, but it is read.
    feed(trailer, image + trailerOf("", usual), 2048);
    expect("no version", trailer.version() == nullptr);
    feed(trailer, image + trailerOf("0.4.0-rc1", usual), 2048);
    expect("version with letters", trailer.version() == nullptr);
    feed(trailer, image + trailerOf("1234567890.12345", usual), 2048);
    expect("version without an end", trailer.version() == nullptr);
    feed(trailer, image + trailerOf("1234567890.1234", usual), 2048);
    expect("longest version", trailer.version() != nullptr);
    feed(trailer, image + trailerOf("0.4.0", "\x30\x47" + std::string(70, 'x')), 2048);
    expect("signature longer than its field", trailer.signatureLength() == 0);
    feed(trailer, image + trailerOf("0.4.0", "\x30\xff" + std::string(70, 'x')), 2048);
    expect("signature length in the long form", trailer.signatureLength() == 0);
    feed(trailer, image + trailerOf("0.4.0", ""), 2048);
    expect("no signature in the field", trailer.signatureLength() == 0);

    printf("\n%s\n", failures ? "FAILED" : "PASSED");
    return failures ? 1 : 0;
}
