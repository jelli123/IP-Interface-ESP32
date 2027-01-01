#!/bin/sh
# Build and run the host tests of KNX Secure: the frames and cryptography,
# the management access policies and the bounds of the memory services. The
# address ranges that may reach the device. What is split off a signed
# firmware file, and what a smart card gets to see that signs one. Who may ask
# the page of scripts/gui.py for something. And the TLS layer of the dashboard,
# against the client side of mbedTLS.
#
# Needs a C++ compiler and one PlatformIO build before it, which fetches the
# KNX stack: its portable AES stands in for mbedTLS here.
#
# The TLS tests need mbedTLS 3.6 itself, either installed for pkg-config or
# as a built source tree. Without it they are skipped, and the script says so.
#
#   test/run_host_tests.sh
#   MBEDTLS_DIR=~/src/mbedtls-3.6.3 test/run_host_tests.sh
set -e

root=$(cd "$(dirname "$0")/.." && pwd)
stack=$(ls -d "$root"/.pio/libdeps/*/knx/src/knx 2>/dev/null | head -n 1)

if [ -z "$stack" ]; then
    echo "KNX stack not found - run 'pio run' once first" >&2
    exit 1
fi

out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT

# ECB only: the stack's defaults would also build CBC and CTR, which the
# test does not use.
${CC:-gcc} -O1 -DECB=1 -DCBC=0 -DCTR=0 -c "$stack/aes.c" -o "$out/aes.o"

${CXX:-g++} -std=c++17 -Wall -Wextra -O1 -DKNXSEC_HOST_TEST \
    -DECB=1 -DCBC=0 -DCTR=0 \
    -I "$root/src" -I "$stack" \
    "$root/test/secure_crypto_test.cpp" \
    "$root/src/knx_secure_crypto.cpp" \
    "$root/src/knxip_secure_frames.cpp" \
    "$out/aes.o" \
    -o "$out/secure_crypto_test"

${CXX:-g++} -std=c++17 -Wall -Wextra -O1 \
    -I "$root/src" \
    "$root/test/access_policy_test.cpp" \
    "$root/src/knx_access_policy.cpp" \
    -o "$out/access_policy_test"

${CXX:-g++} -std=c++17 -Wall -Wextra -O1 \
    -I "$root/src" \
    "$root/test/memory_guard_test.cpp" \
    "$root/src/knx_memory_guard.cpp" \
    -o "$out/memory_guard_test"

${CXX:-g++} -std=c++17 -Wall -Wextra -O1 \
    -I "$root/src" \
    "$root/test/net_address_test.cpp" \
    -o "$out/net_address_test"

${CXX:-g++} -std=c++17 -Wall -Wextra -O1 \
    -I "$root/src" \
    "$root/test/fw_trailer_test.cpp" \
    -o "$out/fw_trailer_test"

${CXX:-g++} -std=c++17 -Wall -Wextra -O1 -DKNXSEC_HOST_TEST \
    -DECB=1 -DCBC=0 -DCTR=0 \
    -I "$root/src" -I "$stack" \
    "$root/test/security_proxy_test.cpp" \
    "$root/src/knx_proxy_core.cpp" \
    "$root/src/knx_secure_crypto.cpp" \
    "$out/aes.o" \
    -o "$out/security_proxy_test"

mbedtls_flags=
mbedtls_libs=
if [ -n "$MBEDTLS_DIR" ]; then
    lib=$(dirname "$(find "$MBEDTLS_DIR" -name libmbedtls.a | head -n 1)")
    if [ ! -f "$lib/libmbedtls.a" ]; then
        echo "No libmbedtls.a below $MBEDTLS_DIR - run 'make lib' there" >&2
        exit 1
    fi
    mbedtls_flags="-I$MBEDTLS_DIR/include"
    mbedtls_libs="-L$lib -lmbedtls -lmbedx509 -lmbedcrypto"
elif pkg-config --atleast-version=3.6 mbedtls mbedx509 mbedcrypto 2>/dev/null; then
    mbedtls_flags=$(pkg-config --cflags mbedtls mbedx509 mbedcrypto)
    mbedtls_libs=$(pkg-config --libs mbedtls mbedx509 mbedcrypto)
fi

if [ -n "$mbedtls_libs" ]; then
    # Unquoted on purpose, these are lists of flags.
    ${CXX:-g++} -std=c++17 -Wall -Wextra -O1 \
        -I "$root/src" $mbedtls_flags \
        "$root/test/tls_engine_test.cpp" \
        "$root/src/tls_engine.cpp" \
        $mbedtls_libs \
        -o "$out/tls_engine_test"

    ${CXX:-g++} -std=c++17 -Wall -Wextra -O1 \
        -I "$root/src" $mbedtls_flags \
        "$root/test/tls_import_test.cpp" \
        "$root/src/tls_import.cpp" \
        "$root/src/tls_engine.cpp" \
        $mbedtls_libs \
        -o "$out/tls_import_test"
fi

"$out/secure_crypto_test"
echo
"$out/access_policy_test"
echo
"$out/memory_guard_test"
echo
"$out/net_address_test"
echo
"$out/fw_trailer_test"
echo
python3 "$root/test/tcos_card_test.py"
echo
python3 "$root/test/gui_test.py"
echo
"$out/security_proxy_test"
echo
if [ -n "$mbedtls_libs" ]; then
    "$out/tls_engine_test"
    echo
    "$out/tls_import_test"
else
    echo "SKIPPED: tls_engine_test and tls_import_test, no mbedTLS 3.6 found (see MBEDTLS_DIR)"
fi
