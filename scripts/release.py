"""Builds, signs and lays out a release for the update manifest.

Run by hand, not by PlatformIO:

    python scripts/release.py            # alle Umgebungen
    python scripts/release.py -e esp32s3
    python scripts/release.py --no-build # nur signieren, was schon gebaut ist
    python scripts/release.py --new-key  # einmalig: Schluessel anlegen

Result in release/:

    firmware_<env>_<version>.bin   one per environment, signed
    manifest.json                  ready for UPDATE_MANIFEST_URL

The signature is made here and not on GitHub: whoever gets into the account
there can replace the files, but not sign them. The key is a file outside the
repository, protected with a password. Its public half is in
include/firmware_key.h and with that in every device. Needs openssl.

The manifest is keyed by chip family, mirroring UPDATE_CHIP_KEY in
src/ota_service.cpp - a device only ever looks up its own family. Two
environments of the same family (esp32s3 and esp32s3_trace) therefore cannot
both appear; the canonical one wins and the other is only written as a file.
"""

import argparse
import configparser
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
PUBLIC_KEY_HEADER = os.path.join(ROOT, "include", "firmware_key.h")
MIN_PASSWORD = 12

# What goes behind the image, see src/fw_trailer.h.
MAGIC = b"SBIPSIG1"
VERSION_LENGTH = 16
SIGNATURE_LENGTH = 72

# What ends up in the firmware, same as in scripts/version_bump.py.
SOURCES = ("src", "include", "scripts", "platformio.ini", "*.csv")

# Same mapping as UPDATE_CHIP_KEY in src/ota_service.cpp. Keep them in step:
# a key the firmware does not ask for makes the update look misconfigured.
CHIP_KEYS = {
    "esp32s3": "ESP32-S3",
}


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

    sys.exit("platformio not found - install it or put it on PATH")


def environments():
    parser = configparser.ConfigParser()
    parser.read(os.path.join(ROOT, "platformio.ini"), encoding="utf-8")
    return [s[4:] for s in parser.sections() if s.startswith("env:")]


def firmware_version():
    header = os.path.join(ROOT, "include", "interface_config.h")
    with open(header, "r", encoding="utf-8") as handle:
        match = re.search(r'#define\s+FIRMWARE_VERSION\s+"([^"]+)"', handle.read())

    if not match:
        sys.exit("FIRMWARE_VERSION not found in include/interface_config.h")
    return match.group(1)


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
        sys.exit("%s does not hold version %s - build it first" % (path, version))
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
        sys.exit("not a git repository - a release needs to say what it was built from")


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
        sys.exit("openssl not found - install it or put it on PATH")
    return result.stdout if result.returncode == 0 else None


def public_key():
    """The key the devices know, out of the header. None as long as there is none."""
    with open(PUBLIC_KEY_HEADER, "r", encoding="utf-8") as handle:
        match = re.search(
            r"-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----\n",
            handle.read(), re.S)
    return match.group(0) if match else None


def public_half(key_file, password):
    pem = openssl(["pkey", "-in", key_file, "-passin", "env:SBIP_KEY_PASSWORD", "-pubout"],
                  password)
    return pem.decode("ascii").replace("\r\n", "\n") if pem else None


def new_key(key_file):
    """Create the key, once. The public half goes into the repository."""
    if os.path.exists(key_file):
        sys.exit("%s exists already and is not overwritten" % key_file)

    if public_key():
        print("This repository has a signing key already. Devices that know it will\n"
              "refuse online updates signed with a new one: each of them then needs one\n"
              "upload by hand. If the old key is in a backup, take that instead.\n")
        if input("Type 'new' to go on: ").strip() != "new":
            sys.exit("nothing changed")

    print("A new key for signing releases. Its password is asked for with every release.")
    password = getpass.getpass("Password, at least %d characters: " % MIN_PASSWORD)
    if len(password) < MIN_PASSWORD:
        sys.exit("too short - nothing created")
    if getpass.getpass("Once more: ") != password:
        sys.exit("these two differ - nothing created")

    plain = openssl(["genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"])
    # scrypt, because copies of this file are meant to lie around on backups.
    key = plain and openssl(["pkcs8", "-topk8", "-scrypt", "-passout", "env:SBIP_KEY_PASSWORD"],
                            password, plain)
    if not key:
        sys.exit("openssl could not create the key")

    os.makedirs(os.path.dirname(key_file), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(key)

    public = public_half(key_file, password)
    if not public:
        sys.exit("%s cannot be read back" % key_file)

    with open(PUBLIC_KEY_HEADER, "r", encoding="utf-8") as handle:
        header = handle.read()
    header, count = re.subn(r'R"\(.*?\)"', lambda _: 'R"(%s)"' % public, header, flags=re.S)
    if count != 1:
        sys.exit("no place for the public key in include/firmware_key.h")
    with open(PUBLIC_KEY_HEADER, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(header)

    print("""
Key:         %s
Public half: include/firmware_key.h

Now, before anything else:
  1. Put the password and a copy of the key file into your password manager.
  2. Put another copy of the key file on a USB stick.
  3. Commit include/firmware_key.h. Devices know the key from that build on.

After that, a release is one command: python scripts/release.py""" % key_file)


def require_key(key_file):
    """Say what to do when there is nothing to sign with."""
    if not public_key():
        sys.exit("No signing key yet. Create it once:\n\n"
                 "  python scripts/release.py --new-key")

    if not os.path.isfile(key_file):
        sys.exit("The signing key is missing. It belongs here:\n\n"
                 "  %s\n\n"
                 "Copy it there from the password manager or from the USB stick.\n"
                 "If it is lost for good: python scripts/release.py --new-key" % key_file)


def unlock(key_file):
    """Ask for the password until it opens the key. Returns the password."""
    for _ in range(3):
        password = getpass.getpass("Password of the signing key: ")
        public = public_half(key_file, password)
        if public is None:
            print("  ! wrong password, or not a key file")
        elif public != public_key():
            sys.exit("%s is another key than the one in include/firmware_key.h -\n"
                     "no device would accept it" % key_file)
        else:
            return password
    sys.exit("nothing was signed")


def sign(source, target, version, key_file, password):
    """Copy an image and put the trailer behind it, see src/fw_trailer.h."""
    with open(source, "rb") as handle:
        signed = handle.read() + MAGIC + version.encode("ascii").ljust(VERSION_LENGTH, b"\0")

    signature = openssl(["dgst", "-sha256", "-sign", key_file, "-passin", "env:SBIP_KEY_PASSWORD"],
                        password, signed)
    if not signature or len(signature) > SIGNATURE_LENGTH:
        sys.exit("openssl could not sign %s" % source)

    with open(target, "wb") as handle:
        handle.write(signed + signature.ljust(SIGNATURE_LENGTH, b"\0"))


def verify(path):
    """Check a signed file the way a device does, with the key it knows."""
    with open(path, "rb") as handle:
        content = handle.read()

    signed, signature = content[:-SIGNATURE_LENGTH], content[-SIGNATURE_LENGTH:]

    with tempfile.TemporaryDirectory() as folder:
        key = os.path.join(folder, "key.pem")
        sig = os.path.join(folder, "signature")
        with open(key, "w", encoding="ascii", newline="\n") as handle:
            handle.write(public_key())
        with open(sig, "wb") as handle:
            handle.write(signature[:signature[1] + 2])
        return openssl(["dgst", "-sha256", "-verify", key, "-signature", sig], data=signed) is not None


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-e", "--env", action="append", dest="envs",
                    help="only this environment, may be repeated")
    ap.add_argument("--no-build", action="store_true",
                    help="sign what .pio/build already holds")
    ap.add_argument("--key", default=KEY_FILE, metavar="FILE",
                    help="the signing key, default: %(default)s")
    ap.add_argument("--new-key", action="store_true",
                    help="create the signing key, once")
    args = ap.parse_args()

    if args.new_key:
        new_key(args.key)
        return

    version = firmware_version()
    if not re.fullmatch(r"[0-9.]{1,%d}" % (VERSION_LENGTH - 1), version):
        sys.exit("FIRMWARE_VERSION %s: only digits and dots can be signed" % version)
    envs = args.envs or environments()
    unknown = [e for e in envs if e not in environments()]
    if unknown:
        sys.exit("unknown environment(s): " + ", ".join(unknown))

    # Everything that can fail comes before the build, nobody waits for that.
    require_key(args.key)

    changed = uncommitted()
    if changed and not args.no_build:
        sys.exit("These are not committed. A release has to be built from what is:\n\n" + changed)

    password = unlock(args.key)

    if not args.no_build:
        command = [platformio(), "run"]
        for env in envs:
            command += ["-e", env]

        print("Building: " + ", ".join(envs), flush=True)
        if subprocess.call(command, cwd=ROOT) != 0:
            sys.exit("the build failed - nothing was signed")

    os.makedirs(RELEASE_DIR, exist_ok=True)

    ota = {}
    taken = {}

    for env in envs:
        source = os.path.join(ROOT, ".pio", "build", env, "firmware.bin")
        if not os.path.isfile(source):
            print("  %-14s no firmware.bin, skipped" % env)
            continue

        number, commit = build_id(source, version)
        if commit.endswith("+") or commit == "nogit":
            sys.exit("%s was built from sources that are not committed - not signed" % env)

        name = "firmware_%s_%s.bin" % (env, version)
        target = os.path.join(RELEASE_DIR, name)

        # An image that is already committed has been published, and the
        # digest in the manifest is what a device checks against. Every build
        # differs anyway - its time sits in it - so this is about the version
        # number, not about the bytes.
        if os.path.isfile(target) and tracked(target):
            print("  ! %s is already committed - bump FIRMWARE_VERSION" % name)

        sign(source, target, version, args.key, password)
        if not verify(target):
            os.remove(target)
            sys.exit("the signature of %s does not fit - removed" % name)

        digest = sha256(target)
        size = os.path.getsize(target)

        print("  %-14s %-42s %7.1f KiB  %s" % (env, name, size / 1024.0, digest[:16]))

        key = CHIP_KEYS.get(env)
        if key is None:
            continue                      # a variant, file only

        if key in taken:
            print("      ^ %s already covered by %s, not in the manifest"
                  % (key, taken[key]))
            continue

        taken[key] = env
        ota[key] = {"path": name, "sha256": digest, "build": number}

    if not ota:
        sys.exit("nothing for the manifest - it stays as it is")

    manifest = {"version": version, "ota": ota}
    path = os.path.join(RELEASE_DIR, "manifest.json")

    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, indent=2)
        handle.write("\n")

    print("""
Signed and checked: version %s, %d target(s) in manifest.json. Publish it with

  git add release
  git commit -m "release: version %s"
  git push

Devices find it when update_url is the raw URL of release/manifest.json."""
          % (version, len(ota), version))


if __name__ == "__main__":
    main()
