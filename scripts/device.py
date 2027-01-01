"""Prepares a device over USB: the firmware, and settings for its first start.

Used by gui.py. Needs pyserial and esptool, PlatformIO has both.

The settings go into a partition of their own. The device takes them over when
it starts and erases them, see src/preset.h. Everything else in its flash stays
as it is: what ETS has written, the certificate, the key of its KNX label.
"""

import csv
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zlib

import serial
import serial.tools.list_ports

from release import ROOT, Problem

PACKAGES = os.path.join(os.path.expanduser("~"), ".platformio", "packages")
ESPTOOL = os.path.join(PACKAGES, "tool-esptoolpy", "esptool.py")
BOOT_APP0 = os.path.join(PACKAGES, "framework-arduinoespressif32", "tools", "partitions",
                         "boot_app0.bin")

TABLE = 0x8000          # where the partition table is
MAGIC = b"SBIPSET1"     # see src/preset.h

# Seconds a device gets to start and to find its network.
START = 45


def ports():
    """Serial ports that are on USB, as {name: description}."""
    return {port.device: port.description or port.device
            for port in serial.tools.list_ports.comports() if port.vid is not None}


def partitions():
    """{name: (offset, size)} of partitions_8mb.csv"""
    with open(os.path.join(ROOT, "partitions_8mb.csv"), "r", encoding="utf-8") as handle:
        rows = csv.reader(line for line in handle if line.strip() and not line.startswith("#"))
        return {row[0].strip(): (int(row[3], 0), int(row[4], 0)) for row in rows}


def preset(settings):
    """The contents of the partition, from what has been filled in."""
    lines = []

    def add(key, *values):
        text = "\t".join(values)
        if re.search(r"[\x00-\x08\x0a-\x1f\x7f]", text) or text.count("\t") >= len(values):
            raise Problem("There is a control character in: %s" % key)
        lines.append("%s=%s\n" % (key, text))

    # The profile first: a password is only accepted if a button resets it.
    if settings.get("hwconfig"):
        add("hwconfig", json.dumps(settings["hwconfig"], separators=(",", ":")))
    if settings.get("name"):
        add("name", settings["name"])
    if settings.get("wifi"):
        add("wifi", settings["wifi"]["ssid"], settings["wifi"]["password"])
    if settings.get("login"):
        add("login", settings["login"]["user"], settings["login"]["password"])
    for key in ("led_brightness", "led_heartbeat"):
        if settings.get(key) is not None:
            add(key, str(int(settings[key])))

    text = "".join(lines).encode("utf-8")
    image = MAGIC + struct.pack("<II", len(text), zlib.crc32(text)) + text
    if len(image) > partitions()["preset"][1]:
        raise Problem("These settings are too long for the device")
    return image if lines else None


def esptool(port, run, after, *args):
    command = [sys.executable, ESPTOOL, "--chip", "esp32s3", "--port", port, "--baud", "460800",
               "--before", "default-reset", "--after", after] + list(args)
    if run(command, cwd=ROOT) != 0:
        raise Problem("esptool did not get through to the device")


def stored_partitions(table):
    """Names in a partition table as it is in the flash."""
    entries = (table[at:at + 32] for at in range(0, len(table), 32))
    return [entry[12:28].rstrip(b"\0").decode("ascii", "replace")
            for entry in entries if entry[:2] == b"\xaa\x50"]


def write(port, env, image, run=subprocess.call):
    """Write the firmware of env, or none if that is None, and the settings."""
    place = partitions()
    build = os.path.join(ROOT, ".pio", "build", env or "")
    files = []

    if env:
        files += ["0x0", os.path.join(build, "bootloader.bin"),
                  hex(TABLE), os.path.join(build, "partitions.bin"),
                  hex(place["otadata"][0]), BOOT_APP0,
                  hex(place["app0"][0]), os.path.join(build, "firmware.bin")]

    # Deleted again right away, there are passwords in it.
    with tempfile.TemporaryDirectory() as folder:
        if not env:
            table = os.path.join(folder, "table.bin")
            esptool(port, run, "hard-reset", "read-flash", hex(TABLE), "0xc00", table)
            with open(table, "rb") as handle:
                if "preset" not in stored_partitions(handle.read()):
                    raise Problem("The firmware on this device does not take settings over USB\n"
                                  "yet. Write the firmware along with them.")
        if image:
            path = os.path.join(folder, "preset.bin")
            with open(path, "wb") as handle:
                handle.write(image)
            files += [hex(place["preset"][0]), path]

        # Without a reset: start() does that, when it is there to listen.
        esptool(port, run, "no-reset", "write-flash", "-z", "--flash-mode", "dio",
                "--flash-freq", "80m", "--flash-size", "detect", *files)


def start(port, say):
    """Start the device and read along. Returns what it has to say."""
    result = {"settings": {}, "done": None, "ip": None, "ap": None, "url": None}
    patterns = (("url", r"mDNS: (https://\S+)"), ("ip", r", IP (\d+\.\d+\.\d+\.\d+)$"),
                ("ap", r'AP "(.+)" up at '))

    with serial.Serial() as link:
        link.port, link.baudrate, link.timeout = port, 115200, 0.2
        # DTR would hold GPIO 0 down, and the chip in its boot loader.
        link.dtr = link.rts = False
        link.open()
        link.rts = True
        time.sleep(0.1)
        link.rts = False

        began = time.monotonic()
        rest = b""
        while time.monotonic() - began < START:
            try:
                rest += link.read(4096)
            except serial.SerialException:
                break       # the port went away with the restart
            *lines, rest = rest.split(b"\n")

            for line in lines:
                line = line.decode("utf-8", "replace").strip()
                if not line:
                    continue
                say(line)
                found = re.search(r"Preset: (\w+) (applied|refused - (.*))$", line)
                if found:
                    result["settings"][found.group(1)] = found.group(3) or ""
                elif re.search(r"Preset: (\d+ of \d+ applied|damaged)", line):
                    result["done"] = "damaged" not in line
                for key, pattern in patterns:
                    found = re.search(pattern, line)
                    if found:
                        result[key] = found.group(1)

            if result["url"] and (result["ip"] or result["ap"]):
                break
    return result
