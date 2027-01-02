#!/usr/bin/env python3
"""Host test of scripts/tcos_card.py: what it sends to a card.

The card that signs a release may also open somebody's disks. So the point is
not only that the signature is right, but that nothing is ever sent that could
change the card, and that the last attempt at the PIN is left alone. Only the
PIN itself can be changed, by the reader and with a command of its own.

Needs openssl for a throw-away key, no card and no reader.
"""

import contextlib
import hashlib
import io
import os
import re
import subprocess
import sys
import time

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


CARD = "8949017360000000000"


class FakeReader:
    """A reader with a card that holds one key, in slot 2."""

    def __init__(self, modulus, exponent, private):
        self.modulus, self.exponent, self.private = modulus, exponent, private
        self.tries, self.pin_right = 3, True
        self.once = False           # one signature per PIN
        self.sent, self.pins = [], 0
        self.file, self.slot, self.open = 0, 0, False
        self.idkey, self.can_change, self.changed = True, True, []

    def pin_pad(self, feature=tcos_card.Reader.VERIFY_PIN_DIRECT):
        return 1 if feature == tcos_card.Reader.VERIFY_PIN_DIRECT or self.can_change else None

    def ask_new_pin(self, first):
        self.changed.append(first)
        self.tries = 3 if self.pin_right else self.tries - 1
        return b"\x90\x00" if self.pin_right else bytes([0x63, 0xC0 | self.tries])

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
        if head == "00A4040C" and not self.idkey:
            return b"\x6a\x82"
        if head == "00B00000":
            return b"\x5a\x0a" + bytes.fromhex(CARD + "F") + b"\x90\x00"
        if head == "00A4020C":
            self.file = int.from_bytes(command[5:7], "big")
            return b"\x90\x00" if self.file in (0x2F02, 0x4E04) else b"\x6a\x82"
        if head == "00B30104":
            part = self.modulus.to_bytes(256, "big")[int.from_bytes(command[7:9], "big"):][:253]
            size = bytes([len(part)]) if len(part) < 128 else bytes([0x81, len(part)])
            return b"\x53" + size + part + b"\x90\x00"
        if head == "00B30204":
            return b"\x53\x08" + self.exponent.to_bytes(8, "big") + b"\x90\x00"
        if head == "00200000" and self.tries is None:
            return b"\x69\x85"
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


class FakeService:
    """pcscd with one card, which another program has open and may be using.

    Follows pcsc-lite 2.0.3: who has the lock keeps the others out, a reset has
    to be acknowledged by everybody else, and SCardDisconnect drops the lock
    before it resets the card.
    """

    SHARED, LEAVE, RESET = 2, 0, 1

    def __init__(self, busy=0, resets=False, exclusive=False):
        self.busy, self.resets, self.exclusive = busy, resets, exclusive
        self.locked, self.was_reset = False, False
        self.pin_right = True       # given by the other program
        self.exposed = False        # the PIN was right while others had access
        self.calls = []

        def function(name):
            def call(*args):
                self.calls.append(name)
                return getattr(self, name)(*args)
            return call

        self.library = type("Library", (), {
            name: staticmethod(function(name)) for name in dir(self) if name.startswith("SCard")})

    def SCardEstablishContext(self, *_):
        return 0

    def SCardReleaseContext(self, *_):
        return 0

    def SCardListReaders(self, context, groups, names, length):
        if names:
            names.raw = b"Reader 00 00\0\0"
        length._obj.value = 14
        return 0

    def SCardConnect(self, context, name, share, protocols, card, protocol):
        if self.exclusive or share.value != self.SHARED:
            return 0x8010000B
        card._obj.value = 1
        return 0

    def SCardBeginTransaction(self, card):
        while self.busy > 0:        # the real one does not return either
            self.busy -= 0.01
            time.sleep(0.01)
            self.was_reset = self.resets
        if self.was_reset:
            return 0x80100068
        self.locked = True
        return 0

    def SCardReconnect(self, card, share, protocols, disposition, protocol):
        if disposition.value == self.RESET:
            self.reset()
        self.was_reset = False
        return 0

    def SCardEndTransaction(self, card, disposition):
        if disposition.value == self.RESET:
            self.reset()
        self.unlock()
        return 0

    def SCardDisconnect(self, card, disposition):
        self.unlock()
        if disposition.value == self.RESET:
            self.reset()
        return 0

    def reset(self):
        self.pin_right = False

    def unlock(self):
        self.exposed = self.exposed or self.pin_right
        self.locked = False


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

    def ready(tries=3, **settings):
        reader = FakeReader(modulus, exponent, private)
        reader.tries = tries
        for name, value in settings.items():
            setattr(reader, name, value)
        return reader, tcos_card.Card(reader).set_pin

    reader, set_pin = ready(tries=None)
    set_pin(CARD)
    expect("sets the first PIN of a new card", reader.changed == [True] and reader.tries == 3)
    reader, set_pin = ready()
    set_pin(CARD)
    expect("asks for the old one otherwise", reader.changed == [False])
    expect("sends no more than for reading",
           all(command[:4] in tcos_card.COMMANDS for command in reader.sent))

    reader, set_pin = ready(pin_right=False)
    expect("stops after a wrong old PIN", refused(set_pin, CARD) and reader.changed == [False])
    refused(set_pin, CARD)
    expect("leaves the last attempt alone here too",
           reader.tries == 1 and refused(set_pin, CARD) and len(reader.changed) == 2)
    for name, settings in {
        "of a locked card": {"tries": 0},
        "of a card that is something else": {"idkey": False},
        "with a reader that cannot do it": {"can_change": False},
    }.items():
        reader, set_pin = ready(**settings)
        expect("no new PIN " + name, refused(set_pin, CARD) and not reader.changed)
    reader, set_pin = ready()
    expect("no new PIN of another card",
           refused(set_pin, CARD.replace("8", "9")) and not reader.changed)

    def reader_of(service):
        library, tcos_card.ctypes.CDLL = tcos_card.ctypes.CDLL, lambda name: service.library
        try:
            return tcos_card.Reader()
        finally:
            tcos_card.ctypes.CDLL = library

    service = FakeService()
    reader = reader_of(service)
    expect("opens a card that another program has open", service.locked)
    expect("does not go on with a PIN given there", not service.pin_right)
    service.pin_right = True
    reader.close()
    expect("lets nobody in before the PIN is forgotten",
           not service.locked and not service.pin_right and not service.exposed)
    def said(service):
        with contextlib.redirect_stderr(io.StringIO()) as text:
            reader_of(service)
        return text.getvalue()

    expect("says nothing when the card is free", said(FakeService()) == "")
    tcos_card.NOTICE = 0.05
    service = FakeService(busy=0.2)
    expect("waits until the other one is done, and says so",
           "waiting" in said(service) and service.locked)
    service = FakeService(busy=0.1, resets=True)
    reader_of(service)
    expect("minds no reset by the other one", service.locked and not service.pin_right)
    tcos_card.PATIENCE = 0.1
    expect("but does not wait for ever", refused(reader_of, FakeService(busy=1)))
    expect("gives up at once if it is taken", refused(reader_of, FakeService(exclusive=True)))

    # Byte by byte, since no reader is around to complain: PC/SC part 10, 2.6.
    asked = []
    reader = tcos_card.Reader.__new__(tcos_card.Reader)
    reader._control = lambda code, data: (
        asked.append((code, data)) or bytes.fromhex("060442000DB2070442000DB3"))
    reader.ask_new_pin(True)
    reader.ask_new_pin(False)
    expect("takes the feature for changing", [code for code, _ in asked[1::2]] == [0x42000DB3] * 2)
    expect("the zeros of a new card are in the command",
           asked[1][1].hex() == "7805820000" "0006" "0806" "0102" "02" "0709" "010202"
                                "000000" "0b000000" "0024000000" "000000000000")
    expect("the old PIN is not",
           asked[3][1].hex() == "7805820000" "0000" "0806" "0302" "03" "0709" "000102"
                                "000000" "04000000" "00240000")

    print("\n%s" % ("FAILED" if failures else "PASSED"))
    return 1 if failures else 0


if __name__ == "__main__":
    # The prompts for the PIN would only confuse in here.
    with contextlib.redirect_stderr(io.StringIO()):
        result = main()
    sys.exit(result)
