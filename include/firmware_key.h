/*
 *  firmware_key.h - Public half of the key that signs the releases.
 *
 *  Written by "python scripts/release.py --new-key". The private half stays
 *  outside the repository. As long as this is empty, no image counts as
 *  signed and the online update refuses them all.
 */
#pragma once

static const char FIRMWARE_PUBLIC_KEY[] = R"()";
