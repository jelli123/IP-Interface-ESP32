/*
 *  tls_import.h - A certificate from outside: check it before it is used.
 *
 *  A certificate the server accepts and browsers do not would lock the user
 *  out of the page that could replace it. So everything that can be known
 *  beforehand is checked here, and refused with a reason a person can act on.
 *
 *  No Arduino in here, test/tls_import_test.cpp runs it on a PC.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include <vector>

#include "tls_engine.h"

struct TlsImport
{
    /** PEM with its terminating NUL: the server's certificate, then the ones
     *  that signed it. Without the root, clients have to know that anyway. */
    std::vector<uint8_t> chain;
    std::vector<uint8_t> key;           ///< DER
    size_t               certificates = 0;
};

/**
 * Sort out what was uploaded.
 *
 * Chain and key may come in any order, in one file or in several put one
 * after the other, with duplicates and with the root certificate - whatever
 * the usual tools leave behind.
 *
 * Does not look at the validity, only the caller knows what time it is.
 *
 * @param text   PEM, terminated by a NUL
 * @param length including that NUL
 * @return nullptr when all is well, otherwise what is wrong with it
 */
const char* tlsImport(const char* text, size_t length, TlsRandom random, TlsImport& out);
