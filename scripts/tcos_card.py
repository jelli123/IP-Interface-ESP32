"""Signs with a TeleSec TCOS card (MyCard, IDKey application).

Called by release.py, needs Python alone and a running pcscd:

    python3 scripts/tcos_card.py info
    python3 scripts/tcos_card.py sign KEY SHA256 [SHA256 ...]
    python3 scripts/tcos_card.py pin CARD

KEY is the SHA-256 of the public key. pin sets the first PIN of a new card, or
changes the one it has; CARD is the number of the card that is meant. Results
go to stdout as JSON, everything meant for the eye to stderr.

The PIN is typed in at the card reader and never reaches the computer. A
reader without a pin pad is not supported for that reason.

The same card may have other duties, like unlocking a disk. Therefore:

  - Only the commands in COMMANDS are ever sent. They read and compute, none
    of them creates, changes or deletes anything on the card. The one
    exception is pin: it has the reader change the PIN, and nothing else.
  - The last attempt at the PIN is never used. After three wrong ones these
    cards are locked for good, and with them whatever else they open.

The commands are those of a TCOS 3 card in OpenSC (card-tcos.c): it signs by
"deciphering" a padded block, which is the same RSA operation.
"""

import base64
import ctypes
import hashlib
import json
import sys
import threading

PIN_TIMEOUT = 60        # seconds to type in the PIN
NEW_PIN_TIMEOUT = 120   # the same for a new one, which is typed in twice
PATIENCE = 60           # seconds for other programs to be done with the card
NOTICE = 2              # seconds until it says that it waits for them
NULL_PIN = bytes(6)     # what a new card has instead: not digits, but zeros
SLOTS = range(1, 7)     # key files 4E03 to 4E08
KEY_LENGTH = 256        # RSA-2048

IDKEY = bytes.fromhex("D2760000030C01")
CARD_NUMBER = bytes.fromhex("2F02")

# Everything that may be sent to a card, by the first four octets.
COMMANDS = {
    bytes.fromhex("00A4000C"): "select the root",
    bytes.fromhex("00A4020C"): "select a file",
    bytes.fromhex("00A4040C"): "select the application",
    bytes.fromhex("00B00000"): "read a file",
    bytes.fromhex("00B30104"): "read the modulus",
    bytes.fromhex("00B30204"): "read the exponent",
    bytes.fromhex("00200000"): "ask for the PIN counter",
    bytes.fromhex("002241B8"): "choose the key",
    bytes.fromhex("002A8086"): "compute with the key",
}

# DER in front of a SHA-256 digest, see RFC 8017, 9.2
DIGEST_INFO = bytes.fromhex("3031300D060960864801650304020105000420")


class CardError(Exception):
    pass


class Reader:
    """A card in a reader, by way of pcscd."""

    SCOPE_SYSTEM, SHARE_SHARED, PROTOCOL_T1 = 2, 2, 2
    LEAVE_CARD, RESET_CARD = 0, 1
    NO_READER, IN_USE, WAS_RESET = 0x8010002E, 0x8010000B, 0x80100068
    GET_FEATURES = 0x42000000 + 3400
    VERIFY_PIN_DIRECT, MODIFY_PIN_DIRECT = 0x06, 0x07

    ERRORS = {
        0x8010001D: "pcscd is not running",
        NO_READER: "no card reader found",
        0x8010000C: "no card in the reader",
        0x80100066: "the card does not answer - is it the right way round?",
        0x80100069: "the card has been removed",
        IN_USE: "another program keeps the card - take it out and put it in again",
        0x8010006A: "pcscd refuses access - try it in a terminal of the desktop",
    }

    class IoRequest(ctypes.Structure):
        _fields_ = [("protocol", ctypes.c_ulong), ("length", ctypes.c_ulong)]

    def __init__(self):
        try:
            self._lib = ctypes.CDLL("libpcsclite.so.1")
        except OSError:
            raise CardError("libpcsclite is missing - install pcscd")

        self._context = ctypes.c_long()
        self._card = ctypes.c_long()
        self._call("SCardEstablishContext", ctypes.c_ulong(self.SCOPE_SYSTEM), None, None,
                   ctypes.byref(self._context))
        self._connect()

    def _status(self, function, *args):
        call = getattr(self._lib, function)
        call.restype = ctypes.c_long
        return call(*args) & 0xFFFFFFFF

    def _call(self, function, *args):
        status = self._status(function, *args)
        if status != 0:
            raise CardError(self.ERRORS.get(status, "%s: error %08X" % (function, status)))

    def _connect(self):
        """Take the first reader that has a card in it."""
        length = ctypes.c_ulong()
        self._call("SCardListReaders", self._context, None, None, ctypes.byref(length))
        names = ctypes.create_string_buffer(length.value)
        self._call("SCardListReaders", self._context, None, names, ctypes.byref(length))

        # While another program has the card to itself, these calls do not return.
        # OpenSC reads all of a new card in one go, which takes it more than ten
        # seconds, and it starts with that when somebody else uses the card.
        result = []
        attempt = threading.Thread(daemon=True, target=lambda: result.append(
            self._open(filter(None, names.raw.split(b"\0")))))
        attempt.start()
        attempt.join(NOTICE)
        if attempt.is_alive():
            print("Another program is reading the card, waiting for it (up to %d s)" % PATIENCE,
                  file=sys.stderr, flush=True)
            attempt.join(PATIENCE)

        status = result[0] if result else self.IN_USE
        if status != 0:
            raise CardError(self.ERRORS.get(status, "SCardConnect: error %08X" % status))

    def _open(self, names):
        """Open the card and lock all others out, returns the status.

        Mail clients and browsers with a module for smart cards open every card
        that is put in and never close it, so it cannot be had exclusively. The
        transaction does the same: until it ends, pcscd refuses whatever others
        send to the card. The reset is for a PIN they may have given before.
        """
        mode = ctypes.c_ulong(self.SHARE_SHARED), ctypes.c_ulong(self.PROTOCOL_T1)
        protocol = ctypes.byref(ctypes.c_ulong())

        def reconnect(disposition):
            return self._status("SCardReconnect", self._card, *mode,
                                ctypes.c_ulong(disposition), protocol)

        status = self.NO_READER
        for name in names:
            status = self._status("SCardConnect", self._context, name, *mode,
                                  ctypes.byref(self._card), protocol)
            if status != 0:
                continue
            status = self._status("SCardBeginTransaction", self._card)
            while status == self.WAS_RESET:     # by the one who had it before
                status = (reconnect(self.LEAVE_CARD) or
                          self._status("SCardBeginTransaction", self._card))
            return status or reconnect(self.RESET_CARD)
        return status

    def close(self):
        """Reset the card, which makes it forget that the PIN was right.

        This has to come with the end of the transaction. SCardDisconnect lets
        the others in first and resets the card after that.
        """
        if self._card:
            ended = self._status("SCardEndTransaction", self._card,
                                 ctypes.c_ulong(self.RESET_CARD))
            self._status("SCardDisconnect", self._card,
                         ctypes.c_ulong(self.RESET_CARD if ended else self.LEAVE_CARD))
        self._status("SCardReleaseContext", self._context)

    def transmit(self, command):
        answer = ctypes.create_string_buffer(KEY_LENGTH + 64)
        length = ctypes.c_ulong(len(answer))
        request = self.IoRequest(self.PROTOCOL_T1, ctypes.sizeof(self.IoRequest))
        self._call("SCardTransmit", self._card, ctypes.byref(request), command,
                   ctypes.c_ulong(len(command)), None, answer, ctypes.byref(length))
        return answer.raw[:length.value]

    def _control(self, code, data):
        answer = ctypes.create_string_buffer(256)
        length = ctypes.c_ulong()
        self._call("SCardControl", self._card, ctypes.c_ulong(code), data,
                   ctypes.c_ulong(len(data)), answer, ctypes.c_ulong(len(answer)),
                   ctypes.byref(length))
        return answer.raw[:length.value]

    def pin_pad(self, feature=VERIFY_PIN_DIRECT):
        """Code of the reader's own PIN entry, None if it has no pin pad."""
        features = self._control(self.GET_FEATURES, b"")
        for at in range(0, len(features) - 5, 6):
            if features[at] == feature:
                return int.from_bytes(features[at + 2:at + 6], "big")
        return None

    def ask_pin(self):
        """Have the PIN typed in at the reader, which passes it to the card."""
        return self._control(self.pin_pad(), bytes([
            PIN_TIMEOUT, 5,         # seconds until the first and the next key
            0x82, 0x00, 0x04,       # ASCII digits, no padding
            8, 6,                   # longest and shortest PIN
            0x02,                   # finished with OK
            0x00, 0x07, 0x09, 0x00, # no message of our own, language
            0x00, 0x00, 0x00,
            4, 0, 0, 0,             # length of the command that follows
            0x00, 0x20, 0x00, 0x00, # VERIFY, global PIN
        ]))

    def ask_new_pin(self, first):
        """Have a new PIN typed in at the reader, twice, and the old one before.

        first is for a card without a PIN. Its zeros cannot be typed in, so they
        are in the command already and only the new PIN is asked for.

        The reader puts the digits into the command. The structure is the one of
        PC/SC part 10, filled in the way the driver of the cyberJack does it.
        """
        command = bytes.fromhex("00240000")     # CHANGE REFERENCE DATA, global PIN
        if first:
            # Length 0 has the reader work it out. Any other goes to the card as
            # it is, which answers 6A87 then.
            command += b"\0" + NULL_PIN

        return self._control(self.pin_pad(self.MODIFY_PIN_DIRECT), bytes([
            NEW_PIN_TIMEOUT, 5,     # seconds until the first and the next key
            0x82, 0x00, 0x00,       # ASCII digits, no padding
            0,                      # where the old PIN goes
            len(NULL_PIN) if first else 0,      # and the new one, 0: right behind
            8, 6,                   # longest and shortest PIN
            0x01 if first else 0x03,            # 1: the new PIN twice, 2: the old one before
            0x02,                   # finished with OK
            2 if first else 3,      # so many prompts, and which
            0x07, 0x09,             # language
            1 if first else 0,      # 0: PIN, 1: new PIN, 2: once more
            2 if first else 1,
            2,
            0x00, 0x00, 0x00,
            len(command), 0, 0, 0,
        ]) + command)


class Card:
    def __init__(self, reader):
        self._reader = reader

    def _send(self, command):
        """@return status word and data. Nothing that could change the card."""
        known = command[:4] in COMMANDS
        # With data, this one would be an attempt at the PIN.
        if not known or (command[1] == 0x20 and len(command) != 4):
            raise CardError("not sent, this could change the card: %s" % command[:4].hex())

        answer = self._reader.transmit(command)
        if len(answer) < 2:
            raise CardError("the card gave no answer")
        return int.from_bytes(answer[-2:], "big"), answer[:-2]

    def _expect(self, command):
        status, data = self._send(command)
        if status != 0x9000:
            raise CardError("the card answers %04X to '%s'" % (status, COMMANDS[command[:4]]))
        return data

    def _root(self):
        self._expect(bytes.fromhex("00A4000C"))

    def _application(self):
        self._root()
        status, _ = self._send(bytes.fromhex("00A4040C") + bytes([len(IDKEY)]) + IDKEY)
        if status != 0x9000:
            raise CardError("this is not a TCOS card with the IDKey application")

    def number(self):
        self._root()
        self._expect(bytes.fromhex("00A4020C02") + CARD_NUMBER)
        data = self._expect(bytes.fromhex("00B0000000"))
        # 19 digits and one to fill up, see ISO 7812
        return data[2:2 + data[1]].hex().upper()[:19]

    def tries(self):
        """Attempts left at the PIN, None while it has not been set."""
        self._root()
        status, _ = self._send(bytes.fromhex("00200000"))
        if status & 0xFFF0 == 0x63C0:
            return status & 0x0F
        if status == 0x6983:
            return 0
        if status == 0x6985:
            return None
        raise CardError("the card answers %04X to '%s'"
                        % (status, COMMANDS[bytes.fromhex("00200000")]))

    def _record(self, number, offset):
        data = self._expect(bytes([0x00, 0xB3, number, 0x04, 0x04, 0x54, 0x02,
                                   offset >> 8, offset & 0xFF, 0x00]))
        # Tag 53, then the length, with 81 in front of it from 128 on.
        start = 3 if data[1:2] == b"\x81" else 2
        value = data[start:start + data[start - 1]] if len(data) > start else b""
        if data[:1] != b"\x53" or not value:
            raise CardError("the card stores this key in a way that is not known here")
        return value

    def public_key(self, slot):
        """(modulus, exponent) of a slot, None if it holds no RSA-2048 key."""
        self._application()
        status, _ = self._send(bytes.fromhex("00A4020C02") + (0x4E02 + slot).to_bytes(2, "big"))
        if status != 0x9000:
            return None
        try:
            modulus = b""
            while len(modulus) < KEY_LENGTH:
                modulus += self._record(1, len(modulus))
            exponent = self._record(2, 0)
        except CardError:
            return None
        if len(modulus) != KEY_LENGTH or modulus[0] < 0x80:
            return None
        return int.from_bytes(modulus, "big"), int.from_bytes(exponent, "big")

    def keys(self):
        """The public keys of all slots, as {slot: (modulus, exponent)}."""
        found = ((slot, self.public_key(slot)) for slot in SLOTS)
        return {slot: key for slot, key in found if key}

    def _tries_to_spare(self):
        """Like tries(), but refuses to go on with the last one."""
        tries = self.tries()
        if tries == 0:
            raise CardError("the PIN of this card is locked")
        if tries == 1:
            raise CardError("only one attempt at the PIN is left and not risked here. The right\n"
                            "PIN, given where the card is used otherwise, brings back all three.")
        return tries

    def _typed_in(self, answer, seconds):
        """What came of an entry at the reader, in its words or the card's."""
        status = int.from_bytes(answer[-2:], "big")
        if status != 0x9000:
            raise CardError({
                0x6400: "no PIN within %d seconds" % seconds,
                0x6401: "cancelled at the reader",
                0x6402: "the two entries of the new PIN differ",
                0x6403: "a PIN has 6 to 8 digits",
                0x6983: "wrong PIN - the card is locked now",
                0x6B80: "this reader does not take the PIN that way",
            }.get(status, "wrong PIN, attempts left: %d" % (status & 0x0F)
                  if status & 0xFFF0 == 0x63C0 else "the PIN was not accepted (%04X)" % status))

    def _login(self):
        tries = self._tries_to_spare()
        if tries is None:
            raise CardError("this card has no PIN yet")
        if self._reader.pin_pad() is None:
            raise CardError("this reader has no pin pad")

        print("\aEnter the PIN at the card reader (attempts left: %d, time: %d s)"
              % (tries, PIN_TIMEOUT), file=sys.stderr, flush=True)
        self._typed_in(self._reader.ask_pin(), PIN_TIMEOUT)
        print("The PIN is right.", file=sys.stderr, flush=True)

    def set_pin(self, number):
        """The first PIN of a new card, or another one. Changes nothing else."""
        self._application()         # leave the PIN of a bank card alone
        if self.number() != number:
            raise CardError("this is not the card from before")
        tries = self._tries_to_spare()
        if self._reader.pin_pad(Reader.MODIFY_PIN_DIRECT) is None:
            raise CardError("this reader cannot set a PIN with its pin pad")

        if tries is None:
            print("\aAt the card reader: new PIN (6 to 8 digits), OK, once more, OK (time: %d s)"
                  % NEW_PIN_TIMEOUT, file=sys.stderr, flush=True)
        else:
            print("\aAt the card reader: old PIN, OK, new PIN (6 to 8 digits), OK, the new one "
                  "once more, OK (attempts left: %d, time: %d s)"
                  % (tries, NEW_PIN_TIMEOUT), file=sys.stderr, flush=True)
        self._root()
        self._typed_in(self._reader.ask_new_pin(tries is None), NEW_PIN_TIMEOUT)

    def _compute(self, slot, block, key):
        """Status word and signature of a padded block. Checked already."""
        modulus, exponent = key
        self._application()
        self._expect(bytes.fromhex("002241B8038401") + bytes([0x83 + slot]))

        # The octet in front says "no padding". OpenSC sends 02 to sign and 00
        # to decipher, and a card that minds the one may take the other.
        for indicator in (b"\x02", b"\x00"):
            status, data = self._send(bytes.fromhex("002A8086") + b"\x00\x01\x01" +
                                      indicator + block + b"\x00\x00")
            if status == 0x6982:
                return status, None
            if status == 0x9000:
                check = pow(int.from_bytes(data, "big"), exponent, modulus)
                if check == int.from_bytes(block, "big"):
                    return status, data.rjust(KEY_LENGTH, b"\0")
        return status, None

    def sign(self, slot, digests):
        """RSA signatures, PKCS#1 v1.5. One PIN for all, if the card agrees."""
        key = self.public_key(slot)
        signatures = []

        self._login()
        for digest in digests:
            tail = b"\x00" + DIGEST_INFO + digest
            block = b"\x00\x01".ljust(KEY_LENGTH - len(tail), b"\xff") + tail

            status, signature = self._compute(slot, block, key)
            if status == 0x6982 and signatures:
                self._login()   # the PIN was good for one signature only
                status, signature = self._compute(slot, block, key)
            if not signature:
                raise CardError("the card does not sign with slot %d (%04X)" % (slot, status))
            signatures.append(signature)
        return signatures


def der(tag, content):
    length = len(content)
    if length < 0x80:
        return bytes([tag, length]) + content
    octets = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(octets)]) + octets + content


def der_public_key(modulus, exponent):
    """The key the way openssl writes it (SubjectPublicKeyInfo)."""
    def integer(value):
        return der(0x02, value.to_bytes(value.bit_length() // 8 + 1, "big"))

    algorithm = bytes.fromhex("300D06092A864886F70D0101010500")
    return der(0x30, algorithm +
               der(0x03, b"\0" + der(0x30, integer(modulus) + integer(exponent))))


def pem(key):
    text = base64.b64encode(key).decode("ascii")
    lines = [text[at:at + 64] for at in range(0, len(text), 64)]
    return "\n".join(["-----BEGIN PUBLIC KEY-----"] + lines + ["-----END PUBLIC KEY-----", ""])


def info(card):
    return {
        "card": card.number(),
        "tries": card.tries(),
        "keys": {slot: pem(der_public_key(*key)) for slot, key in card.keys().items()},
    }


def sign(card, wanted, digests):
    for slot, key in card.keys().items():
        if hashlib.sha256(der_public_key(*key)).hexdigest() == wanted:
            return [signature.hex() for signature in card.sign(slot, digests)]
    raise CardError("this card does not hold the key")


def main(args):
    if args == ["info"]:
        def task(card):
            return info(card)
    elif len(args) >= 3 and args[0] == "sign":
        digests = [bytes.fromhex(digest) for digest in args[2:]]
        if any(len(digest) != 32 for digest in digests):
            sys.exit("not a SHA-256")

        def task(card):
            return sign(card, args[1], digests)
    elif len(args) == 2 and args[0] == "pin":
        def task(card):
            return card.set_pin(args[1])
    else:
        sys.exit(__doc__)

    reader = None
    try:
        reader = Reader()
        print(json.dumps(task(Card(reader))))
    except CardError as error:
        sys.exit("Card: %s" % error)
    finally:
        if reader:
            reader.close()


if __name__ == "__main__":
    main(sys.argv[1:])
