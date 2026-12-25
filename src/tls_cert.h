/*
 *  tls_cert.h - The certificate the dashboard is served with.
 *
 *  Made by the device itself whenever there is none, for the first connection
 *  after a factory reset or an update from a firmware without HTTPS. Or
 *  uploaded, from a certificate authority the browsers already know.
 *
 *  Kept in the partition "certs", or in the ordinary NVS on a device that
 *  still has a partition table without it.
 *
 *  begin() runs in setup() before the web server starts, everything else in
 *  the async_tcp task. eraseStore() is the exception, the device restarts
 *  right after it.
 */
#pragma once

#include <Arduino.h>

#include <memory>

#include "tls_engine.h"

namespace TlsCert
{
/**
 * Load the certificate.
 *
 * Without a usable one the first connection makes it, not begin(): it says
 * which address the device has, and at the start there is none yet.
 */
void begin();

/**
 * What a new connection is served with. Empty if none could be made, and in
 * the provisioning access point as long as there is none.
 *
 * Replaces an expiring certificate on the way, once the clock is set. Only
 * one of its own: an uploaded one is replaced by whoever uploaded it.
 */
std::shared_ptr<TlsContext> context();

/**
 * Make a new key and certificate, effective for the next connection. An
 * uploaded one is discarded with it.
 */
bool renew(String& error);

/** Longest upload install() is meant for, a chain with RSA keys and its key. */
const size_t INSTALL_MAX = 16384;

/**
 * Use a certificate from outside, effective for the next connection. The
 * present one stays when anything is wrong with it.
 *
 * @param text   PEM, chain and private key in any order, terminated by a NUL
 * @param length including that NUL
 */
bool install(const char* text, size_t length, String& error);

/** Name, validity, fingerprint and connection counters for the dashboard. */
String json();

/** The certificate and its chain, without the key. */
String pem();

/** How many connections may be open at once. Each takes about 40 KiB. */
size_t maxConnections();

/** Forget certificate and key. Part of the factory reset. */
void eraseStore();
} // namespace TlsCert
