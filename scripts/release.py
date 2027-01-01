"""Builds, signs and lays out a release for the update manifest.

Run by hand, not by PlatformIO:

    python scripts/release.py                # alle Umgebungen
    python scripts/release.py -e esp32s3
    python scripts/release.py --no-build     # nur signieren, was schon gebaut ist
    python scripts/release.py --card         # mit der Smartcard signieren

    python scripts/release.py --keys         # wer darf signieren?
    python scripts/release.py --new-key      # Schluesseldatei mit Passwort anlegen
    python scripts/release.py --new-key --card
    python scripts/release.py --card-pin     # PIN der Smartcard setzen oder aendern
    python scripts/release.py --revoke       # Schluessel sperren

    python scripts/gui.py                    # dasselbe im Browser

Result in release/:

    firmware_<env>_<version>.bin   one per environment, signed
    manifest.json                  ready for UPDATE_MANIFEST_URL

The signature is made here and not on GitHub: whoever gets into the account
there can replace the files, but not sign them. Everyone who releases has a key
of their own, either a file outside the repository with a password or one on a
smart card (scripts/tcos_card.py). The public halves are in
include/firmware_keys.h and with that in every device. Needs openssl.

The manifest is keyed by chip family, mirroring UPDATE_CHIP_KEY in
src/ota_service.cpp - a device only ever looks up its own family. Two
environments of the same family (esp32s3 and esp32s3_trace) therefore cannot
both appear; the canonical one wins and the other is only written as a file.
"""

import argparse
import base64
import collections
import configparser
import datetime
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELEASE_DIR = os.path.join(ROOT, "release")

KEY_FILE = os.path.join(os.path.expanduser("~"), ".config", "sbip", "firmware-key.pem")
KEYS_HEADER = os.path.join(ROOT, "include", "firmware_keys.h")
MIN_PASSWORD = 12

CARD_HELPER = os.path.join(ROOT, "scripts", "tcos_card.py")

# What goes behind the image, see src/fw_trailer.h.
MAGIC = b"SBIPSIG1"
VERSION_LENGTH = 16
VERSION = re.compile(r"(?=.{1,%d}$)[0-9]+(\.[0-9]+)*" % (VERSION_LENGTH - 1))
SIGNATURE_LENGTH = 256

# What ends up in the firmware, same as in scripts/version_bump.py.
SOURCES = ("src", "include", "scripts", "platformio.ini", "*.csv")

# Same mapping as UPDATE_CHIP_KEY in src/ota_service.cpp. Keep them in step:
# a key the firmware does not ask for makes the update look misconfigured.
CHIP_KEYS = {
    "esp32s3": "ESP32-S3",
}


# Where the lines go that tell what is being done. gui.py puts its own here.
say = print


class Problem(Exception):
    """Ends what was asked for. The text says why, and what helps."""


class WrongPassword(Problem):
    pass


class NotSigned(Problem):
    """What has been built is still there and can be signed without a build."""


def platformio():
    """The PlatformIO executable, which is rarely on PATH."""
    for name in ("pio", "platformio"):
        found = shutil.which(name)
        if found:
            return found

    home = os.path.expanduser("~")
    for candidate in (
        os.path.join(home, ".platformio", "penv", "Scripts", "platformio.exe"),
        os.path.join(home, ".platformio", "penv", "bin", "platformio"),
    ):
        if os.path.isfile(candidate):
            return candidate

    raise Problem("platformio not found - install it or put it on PATH")


def environments():
    parser = configparser.ConfigParser()
    parser.read(os.path.join(ROOT, "platformio.ini"), encoding="utf-8")
    return [s[4:] for s in parser.sections() if s.startswith("env:")]


def firmware_version():
    header = os.path.join(ROOT, "include", "interface_config.h")
    with open(header, "r", encoding="utf-8") as handle:
        match = re.search(r'#define\s+FIRMWARE_VERSION\s+"([^"]+)"', handle.read())

    if not match:
        raise Problem("FIRMWARE_VERSION not found in include/interface_config.h")
    return match.group(1)


def set_version(version):
    """Write FIRMWARE_VERSION, for the next release."""
    if not VERSION.fullmatch(version):
        raise Problem("A version is digits with dots in between, like 1.2.3")

    def order(text):
        return [int(part) for part in text.split(".")]

    released = released_version()
    if released and order(version) <= order(released):
        raise Problem("Version %s is not above %s, the last release. Devices would not take it."
                      % (version, released))

    header = os.path.join(ROOT, "include", "interface_config.h")
    with open(header, "r", encoding="utf-8", newline="") as handle:
        text = handle.read()
    with open(header, "w", encoding="utf-8", newline="") as handle:
        handle.write(re.sub(r'(?<=#define FIRMWARE_VERSION)(\s+)"[^"]+"',
                            r'\g<1>"%s"' % version, text, count=1))


def build_id(path, version):
    """Number and hash out of the image itself, see recordOwnSlot().

    src/build_info.h may be newer than the image: every call of PlatformIO
    writes it, whether it compiles or not.
    """
    with open(path, "rb") as handle:
        match = re.search(
            re.escape(version).encode() + rb" #(\d+) ([0-9a-f]+\+?|nogit), ",
            handle.read(),
        )

    if not match:
        raise Problem("%s does not hold version %s - build it first" % (path, version))
    return int(match.group(1)), match.group(2).decode()


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tracked(path):
    """Is this file already committed? Then replacing it is worth a word."""
    try:
        return subprocess.call(
            ["git", "ls-files", "--error-unmatch", path],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) == 0
    except OSError:
        return False


def uncommitted():
    """Changed files that would go into the image."""
    try:
        return subprocess.check_output(
            ("git", "--no-optional-locks", "status", "--porcelain", "--") + SOURCES,
            cwd=ROOT,
        ).decode("utf-8", "replace").rstrip()
    except (OSError, subprocess.CalledProcessError):
        raise Problem("not a git repository - a release needs to say what it was built from")


def openssl(args, password="", data=None):
    """Output of an openssl call, None if it failed."""
    try:
        result = subprocess.run(
            ["openssl"] + args,
            input=data,
            capture_output=True,
            # Not on the command line, which every user of the computer can read.
            env=dict(os.environ, SBIP_KEY_PASSWORD=password),
        )
    except OSError:
        raise Problem("openssl not found - install it or put it on PATH")
    return result.stdout if result.returncode == 0 else None


# ---------------------------------------------------------------- the key list

# An entry of include/firmware_keys.h. revoked is a date or None.
Key = collections.namedtuple("Key", "name revoked pem")

ENTRY = '    { "%s", %s, R"(%s)" },\n'
LAST_ENTRY = "    { nullptr, nullptr, nullptr } // the end\n"
LIST = re.compile(r"(?<=FIRMWARE_KEYS\[\] = \{\n).*?(?=\};)", re.S)


def render(keys):
    return "".join(
        ENTRY % (key.name, '"%s"' % key.revoked if key.revoked else "nullptr", key.pem)
        for key in keys) + LAST_ENTRY


def read_keys():
    """The keys the next build will know."""
    with open(KEYS_HEADER, "r", encoding="utf-8") as handle:
        block = LIST.search(handle.read())

    keys = [Key(name, revoked or None, pem) for name, revoked, pem in re.findall(
        r'\{ "([^"]+)", (?:nullptr|"([^"]+)"), R"\((.*?)\)" \},', block.group(0), re.S)
    ] if block else []

    # Whatever the compiler sees has to show up in what is printed below.
    if not block or render(keys) != block.group(0):
        raise Problem("include/firmware_keys.h does not look like this script wrote it.\n"
                 "See what has changed: git log -p include/firmware_keys.h")
    return keys


def write_keys(keys):
    with open(KEYS_HEADER, "r", encoding="utf-8") as handle:
        header = handle.read()
    with open(KEYS_HEADER, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(LIST.sub(lambda _: render(keys), header))


def good(keys):
    return [key for key in keys if not key.revoked]


def fingerprint(pem):
    return hashlib.sha256(base64.b64decode("".join(pem.split("\n")[1:-2]))).hexdigest()


def on_card(pem):
    """RSA comes from a card, the key files are ECDSA."""
    return bytes.fromhex("2A864886F70D010101") in base64.b64decode("".join(pem.split("\n")[1:-2]))


def previous_release(version):
    """The manifest of the last committed release that is not this version."""
    def git(*args):
        try:
            return subprocess.check_output(("git",) + args, cwd=ROOT, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            return b""

    for commit in git("log", "--format=%H", "--", "release/manifest.json").decode().split():
        try:
            manifest = json.loads(git("show", commit + ":release/manifest.json"))
        except ValueError:
            continue
        if manifest.get("version") != version:
            return manifest
    return {}


def released_version():
    """Of the last committed release, None if there is none."""
    return previous_release(None).get("version")


def keys_changed_since(commit):
    """An image from before would know other keys than those printed here."""
    return subprocess.call(["git", "diff", "--quiet", commit, "--", KEYS_HEADER], cwd=ROOT) != 0


def key_note(key, previous):
    """previous: the manifest of the last release, which may not tell."""
    if key.revoked:
        return "REVOKED on " + key.revoked
    if "keys" in previous and fingerprint(key.pem) not in previous["keys"].values():
        return "NEW since the last release"
    return ""


def print_keys(keys, previous):
    for key in keys:
        say("  %-24s %-10s %s  %s" % (
            key.name, "card" if on_card(key.pem) else "key file", fingerprint(key.pem)[:16],
            key_note(key, previous)))


def check_known(key, keys, previous, confirm):
    """Would the devices out there accept this key?"""
    known = previous.get("keys")
    if not known or fingerprint(key.pem) in known.values():
        return

    others = [k.name for k in good(keys) if fingerprint(k.pem) in known.values()]
    if others:
        raise Problem("Devices with version %s do not know the key '%s' yet and would refuse the\n"
                      "update. They learn of it with this release, so sign this one with: %s"
                      % (previous["version"], key.name, ", ".join(others)))

    if not confirm("Devices with version %s know none of the keys that are still good. They will\n"
                   "refuse this update online, each of them needs one upload by hand."
                   % previous["version"]):
        raise Problem("nothing was signed")


# ---------------------------------------------------------------- key file

def public_half(key_file, password):
    pem = openssl(["pkey", "-in", key_file, "-passin", "env:SBIP_KEY_PASSWORD", "-pubout"],
                  password)
    return pem.decode("ascii").replace("\r\n", "\n") if pem else None


class KeyFile:
    """Signs with a file that a password opens."""

    def __init__(self, path, keys, password):
        self._path, self._password = path, password
        pem = public_half(path, password)
        if not pem:
            raise WrongPassword("wrong password, or not a key file")
        self.key = listed(pem, keys, path)

    def sign(self, contents):
        return [openssl(["dgst", "-sha256", "-sign", self._path,
                         "-passin", "env:SBIP_KEY_PASSWORD"], self._password, content)
                for content in contents]


def require_key_file(path):
    if not os.path.isfile(path):
        raise Problem("The signing key is missing. It belongs here:\n\n"
                      "  %s\n\n"
                      "Copy it there from the password manager or from the USB stick.\n"
                      "If it is lost for good: python scripts/release.py --new-key" % path)


def refuse_key_file(path):
    if os.path.exists(path):
        raise Problem("%s exists already and is not overwritten" % path)


def check_password(password):
    if len(password) < MIN_PASSWORD:
        raise Problem("The password needs at least %d characters" % MIN_PASSWORD)


def create_key_file(path, password):
    """A new key, protected with a password. Returns the public half."""
    refuse_key_file(path)
    check_password(password)

    plain = openssl(["genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"])
    # scrypt, because copies of this file are meant to lie around on backups.
    key = plain and openssl(["pkcs8", "-topk8", "-scrypt", "-passout", "env:SBIP_KEY_PASSWORD"],
                            password, plain)
    if not key:
        raise Problem("openssl could not create the key")

    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(key)

    pem = public_half(path, password)
    if not pem:
        raise Problem("%s cannot be read back" % path)
    return pem


# ---------------------------------------------------------------- smart card

def card_helper(*args):
    command = ["python3", CARD_HELPER] + list(args)
    # The terminal of a VS Code from Flathub does not get to the card reader.
    if os.path.exists("/.flatpak-info"):
        command = ["flatpak-spawn", "--host"] + command

    try:
        helper = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding="utf-8")
    except OSError as error:
        raise Problem("cannot start the card helper: %s" % error)

    failure = ""
    with helper:
        # Passed on at once: one of these lines asks for the PIN.
        for line in helper.stderr:
            if failure or line.startswith("Card: "):
                failure += line
            else:
                say(line.rstrip("\n"))
        answer = helper.stdout.read()
    if helper.returncode != 0:
        raise Problem(failure.strip() or "the card helper failed")
    return json.loads(answer)


def card_info():
    """Number, attempts at the PIN and public keys of the card. Needs no PIN."""
    return card_helper("info")


def set_pin(card, confirm):
    """The first PIN of a new card or another one, typed in at the reader."""
    if card["tries"] is not None and not confirm(
            "The PIN belongs to the whole card. If it opens anything else, a disk for example,\n"
            "the new PIN counts there too. Its keys stay as they are.\n"
            "Change the PIN of card %s?" % card["card"]):
        raise Problem("the PIN stays as it is")
    card_helper("pin", card["card"])
    say("The PIN of card %s is set." % card["card"])


class SmartCard:
    """Signs with a card, the PIN is typed in at its reader.

    ready() is called in front of that: the build may have taken a while, and
    the reader does not wait for long.
    """

    def __init__(self, keys, ready):
        # Who waits for the build wants to know this before.
        card = card_info()
        self._ready = ready
        found = [key for key in keys if key.pem in card["keys"].values()]
        if not found:
            raise Problem("Card %s holds none of the keys in include/firmware_keys.h.\n"
                          "To add it: python scripts/release.py --new-key --card" % card["card"])

        self.key = listed((good(found) or found)[0].pem, keys, "the card")
        if not card["tries"] or card["tries"] < 2:
            raise Problem("Card %s has %s attempts at the PIN left - the last one is not risked"
                          % (card["card"], card["tries"] or "no"))
        say("Card %s, key '%s'. The PIN is asked for after the build."
            % (card["card"], self.key.name))

    def sign(self, contents):
        if not self._ready():
            raise Problem("cancelled")
        return card_signatures(self.key.pem, contents)


def card_signatures(pem, contents):
    return [bytes.fromhex(signature) for signature in card_helper(
        "sign", fingerprint(pem), *(hashlib.sha256(content).hexdigest() for content in contents))]


def card_key(card, slot, confirm):
    """Take over a key the card has already. Nothing is written to it."""
    pem = card["keys"].get(str(slot))
    if not pem:
        raise Problem("slot %s holds no key" % slot)
    if str(slot) == "1" and not confirm(
            "If this card opens anything else, a disk for example, then most likely with\n"
            "the key in slot 1. Signing needs a card of its own in that case.\n"
            "Is this card for signing only?"):
        raise Problem("nothing was added")
    return pem


def try_card(pem):
    """A public key proves nothing. Only add what can sign as well."""
    say("One signature as a test.")
    content = os.urandom(32)
    if not fits(pem, content, card_signatures(pem, [content])[0]):
        raise Problem("The signature of the card does not fit its key - nothing was added")


# ---------------------------------------------------------------- key commands

def listed(pem, keys, source):
    """The entry of a key that is about to sign."""
    for key in keys:
        if key.pem == pem:
            if key.revoked:
                raise Problem("The key '%s' was revoked on %s and does not sign any more"
                         % (key.name, key.revoked))
            return key
    raise Problem("The key in %s is not in include/firmware_keys.h -\n"
             "no device would accept it" % source)


def check_name(name, keys):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,23}", name):
        raise Problem("The name takes up to 24 letters, digits, spaces, dots and dashes")
    if name.lower() in (key.name.lower() for key in keys):
        raise Problem("There is a key '%s' already, a revoked one keeps its name too" % name)


def check_new(pem, keys):
    for key in keys:
        if key.pem == pem:
            raise Problem("This key is in the list already, as '%s'%s"
                          % (key.name, ", revoked" if key.revoked else ""))


def add_key(name, pem, keys):
    check_name(name, keys)
    check_new(pem, keys)
    write_keys(keys + [Key(name, None, pem)])


def revoke(name):
    """Mark a key as revoked. Returns it and the names of those still good."""
    keys = read_keys()
    key = next((k for k in keys if k.name.lower() == name.lower()), None)
    if not key:
        raise Problem("There is no key '%s', see --keys" % name)
    if key.revoked:
        raise Problem("'%s' was revoked on %s already" % (key.name, key.revoked))

    others = [k.name for k in good(keys) if k is not key]
    if not others:
        raise Problem("'%s' is the only key. Without another one there is nothing left to sign\n"
                      "the release with that revokes it. First: python scripts/release.py --new-key"
                      % key.name)

    today = datetime.date.today().isoformat()
    write_keys([k._replace(revoked=today) if k is key else k for k in keys])
    return key, others


# ---------------------------------------------------------------- signing

def fits(pem, content, signature):
    """Check a signature the way a device does, see src/fw_signature.cpp."""
    if not on_card(pem):
        signature = signature[:signature[1] + 2]    # DER, the rest is zeros

    with tempfile.TemporaryDirectory() as folder:
        key = os.path.join(folder, "key.pem")
        sig = os.path.join(folder, "signature")
        with open(key, "w", encoding="ascii", newline="\n") as handle:
            handle.write(pem)
        with open(sig, "wb") as handle:
            handle.write(signature)
        return openssl(["dgst", "-sha256", "-verify", key, "-signature", sig],
                       data=content) is not None


def to_sign(path, version):
    """An image and the part of the trailer that is signed, see src/fw_trailer.h."""
    with open(path, "rb") as handle:
        return handle.read() + MAGIC + version.encode("ascii").ljust(VERSION_LENGTH, b"\0")


def make_release(envs, no_build, get_signer, confirm, run=subprocess.call):
    """Build, sign and lay out. Returns the manifest and the key that signed it.

    get_signer(keys) opens the key, confirm(text) asks whoever releases, and
    run(command, cwd) starts the build and returns its exit code.
    """
    version = firmware_version()
    if not VERSION.fullmatch(version):
        raise Problem("FIRMWARE_VERSION %s: only digits and dots can be signed" % version)
    envs = envs or environments()
    unknown = [e for e in envs if e not in environments()]
    if unknown:
        raise Problem("unknown environment(s): " + ", ".join(unknown))

    keys = read_keys()
    previous = previous_release(version)

    # Everything that can fail comes before the build, nobody waits for that.
    if not good(keys):
        raise Problem("No signing key yet. Create one:\n\n"
                      "  python scripts/release.py --new-key")

    changed = uncommitted()
    if changed and not no_build:
        raise Problem("These are not committed. A release has to be built from what is:\n\n"
                      + changed)

    # Whoever signs vouches for these as well.
    say("Version %s will trust these keys:" % version)
    print_keys(keys, previous)

    signer = get_signer(keys)
    check_known(signer.key, keys, previous, confirm)

    if not no_build:
        command = [platformio(), "run"]
        for env in envs:
            command += ["-e", env]

        say("Building: " + ", ".join(envs))
        sys.stdout.flush()
        if run(command, cwd=ROOT) != 0:
            raise Problem("the build failed - nothing was signed")

    os.makedirs(RELEASE_DIR, exist_ok=True)

    images = {}
    for env in envs:
        source = os.path.join(ROOT, ".pio", "build", env, "firmware.bin")
        if not os.path.isfile(source):
            say("  %-14s no firmware.bin, skipped" % env)
            continue

        number, commit = build_id(source, version)
        if commit.endswith("+") or commit == "nogit":
            raise Problem("%s was built from sources that are not committed - not signed" % env)
        if keys_changed_since(commit):
            raise Problem("%s was built before include/firmware_keys.h changed - build it again"
                          % env)
        images[env] = (number, to_sign(source, version))

    try:
        signatures = signer.sign([content for _, content in images.values()]) if images else []
    except Problem as problem:
        raise NotSigned(str(problem))

    ota = {}
    taken = {}

    for (env, (number, content)), signature in zip(images.items(), signatures):
        name = "firmware_%s_%s.bin" % (env, version)
        target = os.path.join(RELEASE_DIR, name)

        # An image that is already committed has been published, and the
        # digest in the manifest is what a device checks against. Every build
        # differs anyway - its time sits in it - so this is about the version
        # number, not about the bytes.
        if os.path.isfile(target) and tracked(target):
            say("  ! %s is already committed - bump FIRMWARE_VERSION" % name)

        signature = (signature or b"").ljust(SIGNATURE_LENGTH, b"\0")
        if len(signature) != SIGNATURE_LENGTH or not fits(signer.key.pem, content, signature):
            raise Problem("the signature of %s does not fit - not written" % name)
        with open(target, "wb") as handle:
            handle.write(content + signature)

        digest = sha256(target)
        size = os.path.getsize(target)

        say("  %-14s %-42s %7.1f KiB  %s" % (env, name, size / 1024.0, digest[:16]))

        key = CHIP_KEYS.get(env)
        if key is None:
            continue                      # a variant, file only

        if key in taken:
            say("      ^ %s already covered by %s, not in the manifest"
                % (key, taken[key]))
            continue

        taken[key] = env
        ota[key] = {"path": name, "sha256": digest, "build": number}

    if not ota:
        raise Problem("nothing for the manifest - it stays as it is")

    # Not for the devices: the next release looks up which keys they know.
    manifest = {"version": version, "ota": ota,
                "keys": {key.name: fingerprint(key.pem) for key in good(keys)}}
    path = os.path.join(RELEASE_DIR, "manifest.json")

    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, indent=2)
        handle.write("\n")

    return manifest, signer.key


# ---------------------------------------------------------------- the terminal

def ask_yes(text):
    print("\n" + text)
    return input("Type 'yes' to go on: ").strip() == "yes"


def open_key_file(path, keys):
    require_key_file(path)
    for _ in range(3):
        try:
            return KeyFile(path, keys, getpass.getpass("Password of the signing key: "))
        except WrongPassword as problem:
            print("  ! %s" % problem)
    raise Problem("nothing was signed")


def card_is_in():
    print("\nReady to sign: the next step asks for the PIN at the card reader.")
    input("Press Enter when the card is in: ")
    return True


def new_key(args):
    """Add a key to the list, from a new key file or from a card."""
    keys = read_keys()
    if not args.card:
        refuse_key_file(args.key)

    print("A new key for signing releases. Its name will be public, in the repository\n"
          "and in the log of the devices.")
    name = input("Name: ").strip()
    check_name(name, keys)

    if args.card:
        card = card_info()
        print("Card %s" % card["card"])
        if card["tries"] is None:
            if not ask_yes("This card is new and has no PIN yet. Set one now, at the card reader?"):
                raise Problem("without a PIN the card does not sign")
            set_pin(card, ask_yes)
        for number, pem in sorted(card["keys"].items()):
            holder = next((key.name for key in keys if key.pem == pem), "")
            print("  slot %s  %s  %s" % (number, fingerprint(pem)[:16], holder))

        slot = args.slot
        if slot is None:
            print("\nA card comes with keys that are meant for putting it into service. Better\n"
                  "take one that was made on this card. TeleSec's software puts it into slot 1.")
            slot = input("Slot: ").strip()
        pem = card_key(card, slot, ask_yes)
        check_new(pem, keys)
        try_card(pem)
    else:
        print("Its password is asked for with every release.")
        password = getpass.getpass("Password, at least %d characters: " % MIN_PASSWORD)
        check_password(password)
        if getpass.getpass("Once more: ") != password:
            raise Problem("these two differ - nothing created")
        pem = create_key_file(args.key, password)

    add_key(name, pem, keys)

    print("\nAdded '%s' to include/firmware_keys.h.\n\nNow, before anything else:" % name)
    steps = ["Commit include/firmware_keys.h. Devices know the key from that build on."]
    if not args.card:
        steps = ["Put the password and a copy of %s\n     into your password manager." % args.key,
                 "Put another copy of the key file on a USB stick."] + steps
    known = previous_release(None).get("keys")
    if known:
        steps.append("Sign the next release with a key the devices know already (%s).\n"
                     "     From the one after that on, this key works too." % ", ".join(known))
    for number, step in enumerate(steps, 1):
        print("  %d. %s" % (number, step))

    print("\nAfter that, a release is one command: python scripts/release.py%s"
          % (" --card" if args.card else ""))
    if not good(keys):
        print("\nThis is the only key. Add a second one now: if this one is ever lost or stolen,\n"
              "the other can still reach the devices. Either --new-key --card, or on another\n"
              "computer --new-key, or here --new-key --key FILE.")


def ask_revoke(name):
    keys = read_keys()
    if not good(keys):
        raise Problem("there is no key to revoke")
    if not name:
        print_keys(keys, {})
        name = input("Name of the key to revoke: ").strip()

    key, others = revoke(name)
    print("""'%s' is revoked in include/firmware_keys.h.

Now:
  1. Commit include/firmware_keys.h and raise FIRMWARE_VERSION.
  2. Sign and publish a release with: %s
  3. Update the devices. Each one trusts '%s' until it has installed that
     release.""" % (key.name, ", ".join(others), key.name))


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-e", "--env", action="append", dest="envs",
                    help="only this environment, may be repeated")
    ap.add_argument("--no-build", action="store_true",
                    help="sign what .pio/build already holds")
    ap.add_argument("--key", default=KEY_FILE, metavar="FILE",
                    help="the signing key, default: %(default)s")
    ap.add_argument("--card", action="store_true",
                    help="use the smart card. Without a key file this is the default")
    ap.add_argument("--keys", action="store_true",
                    help="list the keys that may sign")
    ap.add_argument("--new-key", action="store_true",
                    help="add a key, as a new key file or with --card from a smart card")
    ap.add_argument("--slot", type=int, choices=range(1, 7),
                    help="with --new-key --card: which key of the card. Asks if left out")
    ap.add_argument("--card-pin", action="store_true",
                    help="set or change the PIN of the smart card, at its reader")
    ap.add_argument("--revoke", metavar="NAME", nargs="?", const="",
                    help="revoke a key. Without a name: show them and ask")
    args = ap.parse_args()

    if args.new_key:
        new_key(args)
        return
    if args.card_pin:
        set_pin(card_info(), ask_yes)
        return
    if args.revoke is not None:
        ask_revoke(args.revoke)
        return
    if args.keys:
        print_keys(read_keys(), previous_release(firmware_version()))
        return

    def get_signer(keys):
        if args.card or (not os.path.isfile(args.key) and any(on_card(k.pem) for k in good(keys))):
            return SmartCard(keys, card_is_in)
        return open_key_file(args.key, keys)

    try:
        manifest, key = make_release(args.envs, args.no_build, get_signer, ask_yes)
    except NotSigned as problem:
        raise Problem("%s\n\nNothing was signed. What has been built is still there, go on with\n\n"
                      "  python scripts/release.py --no-build%s"
                      % (problem, " --card" if args.card else ""))
    print("""
Signed by '%s' and checked: version %s, %d target(s) in manifest.json.
Publish it with

  git add release
  git commit -m "release: version %s"
  git push

Devices find it when update_url is the raw URL of release/manifest.json."""
          % (key.name, manifest["version"], len(manifest["ota"]), manifest["version"]))


if __name__ == "__main__":
    try:
        main()
    except Problem as problem:
        sys.exit(str(problem))
