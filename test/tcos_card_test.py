#!/usr/bin/env python3
"""Host test of scripts/tcos_card.py: what it sends to a card.

The card that signs a release may also open somebody's disks. So the point is
not only that the signature is right, but that nothing is ever sent that could
change the card, and that the last attempt at the PIN is left alone.

Needs openssl for a throw-away key, no card and no reader.
"""

import contextlib
import hashlib
import io
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import tcos_card  # noqa: E402

failures = 0


def expect(name, ok):
    global failures
    print("%s %s" % ("ok   " if ok else "FAIL ", name))
    failures += not ok


def refused(call, *args):
    try:
        call(*args)
    except tcos_card.CardError:
        return True
    return False


class FakeReader:
    """A reader with a card that holds one key, in slot 2."""

    def __init__(self, modulus, exponent, private):
        self.modulus, self.exponent, self.private = modulus, exponent, private
        self.tries, self.pin_right = 3, True
        self.once = False           # one signature per PIN
        self.sent, self.pins = [], 0
        self.file, self.slot, self.open = 0, 0, False

    def pin_pad(self):
        return 1

    def ask_pin(self):
        self.pins += 1
        self.open = self.pin_right
        self.tries = 3 if self.pin_right else self.tries - 1
        if self.pin_right:
            return b"\x90\x00"
        return bytes([0x63, 0xC0 | self.tries]) if self.tries else b"\x69\x83"

    def transmit(self, command):
        self.sent.append(command)
        head = command[:4].hex().upper()
        if head == "00A4020C":
            self.file = int.from_bytes(command[5:7], "big")
            return b"\x90\x00" if self.file in (0x2F02, 0x4E04) else b"\x6a\x82"
        if head == "00B30104":
            part = self.modulus.to_bytes(256, "big")[int.from_bytes(command[7:9], "big"):][:253]
            size = bytes([len(part)]) if len(part) < 128 else bytes([0x81, len(part)])
            return b"\x53" + size + part + b"\x90\x00"
        if head == "00B30204":
            return b"\x53\x08" + self.exponent.to_bytes(8, "big") + b"\x90\x00"
        if head == "00200000":
            return bytes([0x63, 0xC0 | self.tries]) if self.tries else b"\x69\x83"
        if head == "002241B8":
            self.slot = command[7] - 0x83
        if head == "002A8086":
            if not self.open:
                return b"\x69\x82"
            self.open = not self.once
            block = int.from_bytes(command[8:264], "big")
            return pow(block, self.private, self.modulus).to_bytes(256, "big") + b"\x90\x00"
        return b"\x90\x00"


def throw_away_key():
    """With the exponent a real card has chosen."""
    key = subprocess.run(["openssl", "genpkey", "-algorithm", "RSA",
                          "-pkeyopt", "rsa_keygen_bits:2048",
                          "-pkeyopt", "rsa_keygen_pubexp:1073741953"],
                         check=True, capture_output=True).stdout
    text = subprocess.run(["openssl", "pkey", "-noout", "-text"],
                          input=key, check=True, capture_output=True).stdout.decode()
    public = subprocess.run(["openssl", "pkey", "-pubout"],
                            input=key, check=True, capture_output=True).stdout.decode()

    def number(name):
        return int(re.search(name + r":\s+([0-9a-f:\s]+)", text).group(1)
                   .translate({58: None, 32: None, 10: None}), 16)

    return number("modulus"), 1073741953, number("privateExponent"), public


def main():
    modulus, exponent, private, public = throw_away_key()
    digests = [hashlib.sha256(text).digest() for text in (b"one", b"two")]

    def signs(reader):
        for digest, signature in zip(digests, tcos_card.Card(reader).sign(2, digests)):
            block = pow(int.from_bytes(signature, "big"), exponent, modulus).to_bytes(256, "big")
            if not (block.startswith(b"\x00\x01\xff") and block.endswith(digest)):
                return False
        return True

    reader = FakeReader(modulus, exponent, private)
    found = tcos_card.Card(reader).keys()
    expect("finds the one key", list(found) == [2])
    expect("writes it like openssl",
           tcos_card.pem(tcos_card.der_public_key(*found[2])) == public)
    expect("reading asks for no PIN", reader.pins == 0)

    expect("signs twice with one PIN", signs(reader) and reader.pins == 1 and reader.slot == 2)
    expect("sends nothing that is not on the list",
           all(command[:4] in tcos_card.COMMANDS for command in reader.sent))
    expect("sends no PIN", all(len(command) == 4 for command in reader.sent if command[1] == 0x20))

    reader = FakeReader(modulus, exponent, private)
    reader.once = True
    expect("asks again if the card wants that", signs(reader) and reader.pins == 2)

    reader = FakeReader(modulus, exponent, private)
    reader.pin_right = False
    card = tcos_card.Card(reader)
    expect("stops after a wrong PIN", refused(card.sign, 2, digests) and reader.pins == 1)
    refused(card.sign, 2, digests)
    expect("leaves the last attempt alone",
           refused(card.sign, 2, digests) and reader.pins == 2 and reader.tries == 1)

    reader = FakeReader(modulus, exponent, private)
    card = tcos_card.Card(reader)
    changing = {
        "change the PIN": "0024000006313233343536",
        "unlock the PIN": "002C030006313233343536",
        "create a key": "00460000",
        "delete a file": "00E4000000",
        "create a file": "00E0000000",
        "write a file": "00D6000001AA",
        "write a record": "00DC010401AA",
        "store data": "00DB3FFF01AA",
        "PIN from the keyboard": "0020000006313233343536",
    }
    for name, command in changing.items():
        expect("does not send: " + name, refused(card._send, bytes.fromhex(command)))
    expect("none of these got through", not reader.sent)

    print("\n%s" % ("FAILED" if failures else "PASSED"))
    return 1 if failures else 0


if __name__ == "__main__":
    # The prompts for the PIN would only confuse in here.
    with contextlib.redirect_stderr(io.StringIO()):
        result = main()
    sys.exit(result)
