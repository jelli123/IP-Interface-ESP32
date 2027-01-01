"""Host test of scripts/gui.py and scripts/device.py, without a device.

What the page may be asked by whom, how settings are packed for the device,
and whether the page has a German text for all that can go wrong.

    python3 test/gui_test.py
"""

import ast
import configparser
import json
import os
import re
import struct
import sys
import threading
import time
import types
import urllib.error
import urllib.request
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)

# Nothing here talks to a serial port, and it is not installed everywhere.
for name in ("serial", "serial.tools", "serial.tools.list_ports"):
    sys.modules.setdefault(name, types.ModuleType(name))

import device   # noqa: E402
import gui      # noqa: E402
import release  # noqa: E402

failures = 0


def check(text, ok):
    global failures
    print("  %s %s" % ("ok  " if ok else "FAIL", text))
    failures += not ok


def refuses(function, *args):
    try:
        function(*args)
    except release.Problem:
        return True
    return False


# ---------------------------------------------------------------- settings for the device

def unpack(image):
    """The way src/preset.cpp reads it."""
    length, crc = struct.unpack("<II", image[8:16])
    text = image[16:16 + length]
    assert image[:8] == b"SBIPSET1" and len(text) == length and zlib.crc32(text) == crc
    return [line.split("=", 1) for line in text.decode("utf-8").split("\n")[:-1]]


print("Settings")
full = unpack(device.preset({
    "name": "sbip-keller", "hwconfig": {"knx_rx": 18, "update_url": "https://a/b?c=d"},
    "wifi": {"ssid": "Käse = gut", "password": "a=b c\"\\"},
    "login": {"user": "u", "password": "p"}, "led_brightness": 40, "led_heartbeat": False}))
check("all of them, the profile in front of the login",
      [key for key, _ in full] == ["hwconfig", "name", "wifi", "login", "led_brightness",
                                   "led_heartbeat"])
check("the profile is on one line", json.loads(full[0][1])["update_url"] == "https://a/b?c=d")
check("umlauts, '=' and quotes", full[2][1].split("\t") == ["Käse = gut", "a=b c\"\\"])
check("numbers", [full[4][1], full[5][1]] == ["40", "0"])
check("nothing filled in, nothing to write", device.preset({"name": "", "wifi": None}) is None)
check("no line break smuggled in",
      refuses(device.preset, {"wifi": {"ssid": "a\nlogin=x", "password": ""}}))
check("no tab in a network name",
      refuses(device.preset, {"wifi": {"ssid": "a\tb", "password": "c"}}))
check("not more than the partition holds",
      refuses(device.preset, {"hwconfig": {"update_url": "x" * 20000}}))

print("Partitions")
places = sorted(device.partitions().values())
check("none overlaps, all within 8 MB",
      all(a + size <= b for (a, size), (b, _) in zip(places, places[1:]))
      and sum(places[-1]) <= 0x800000)
entry = b"\xaa\x50\x01\x41" + struct.pack("<II", 0x7FC000, 0x4000) + b"preset".ljust(16, b"\0")
check("found in the table of a device",
      device.stored_partitions(entry + bytes(4) + b"\xff" * 64) == ["preset"])

print("Template")
config = configparser.ConfigParser()
config.read(os.path.join(ROOT, "platformio.ini"), encoding="utf-8")
flags = dict(re.findall(r"-DSBIP_(\w+)=(-?\d+)", config["env:esp32s3"]["build_flags"]))
with open(os.path.join(ROOT, "profiles", "ESP32-S3-DevKitC-1.json"), encoding="utf-8") as handle:
    template = json.load(handle)
pins = {"KNX_UART_NUM": "knx_uart", "KNX_RX_PIN": "knx_rx", "KNX_TX_PIN": "knx_tx",
        "I2C_SDA_PIN": "i2c_sda", "I2C_SCL_PIN": "i2c_scl", "LPC_RESET_PIN": "lpc_reset",
        "LPC_ISP_PIN": "lpc_isp", "LPC_READY_PIN": "lpc_ready", "ETH_SCK_PIN": "eth_sck",
        "ETH_MISO_PIN": "eth_miso", "ETH_MOSI_PIN": "eth_mosi", "ETH_CS_PIN": "eth_cs",
        "SD_SCK_PIN": "sd_sck", "SD_MISO_PIN": "sd_miso", "SD_MOSI_PIN": "sd_mosi",
        "SD_CS_PIN": "sd_cs"}
check("the dev kit has the pins of platformio.ini",
      [flag for flag, key in pins.items() if int(flags[flag]) != template[key]] == [])
check("and its LED", template["leds"][0]["pin"] == int(flags["RGB_PIN"]))


# ---------------------------------------------------------------- German

def texts(node):
    """The strings an expression can turn out as, with their place holders."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.BinOp):
        return texts(node.left)
    if isinstance(node, ast.IfExp):
        return texts(node.body) + texts(node.orelse)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
            and isinstance(node.func.value, ast.Dict):
        return sum((texts(value) for value in node.func.value.values), texts(node.args[1]))
    return []


def spoken(path, names, prefix=""):
    """What a script raises or asks."""
    with open(os.path.join(SCRIPTS, path), encoding="utf-8") as handle:
        source = handle.read()
    # The terminal asks and answers in English.
    source = source.split("# ---------------------------------------------------------------- "
                          "the terminal")[0]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in names and node.args:
            for text in texts(node.args[0]):
                yield prefix + re.sub(r"%0?\d*[sdX]", "3", text)


print("German")
said = set(spoken("release.py", ("Problem", "WrongPassword", "confirm")))
said |= set(spoken("device.py", ("Problem",)))
said |= set(spoken("tcos_card.py", ("CardError",), "Card: "))
import tcos_card  # noqa: E402
said |= {"Card: " + text for text in tcos_card.Reader.ERRORS.values()}
said |= set(spoken("tcos_card.py", ("print",)))     # what to do at the reader
missing = [text for text in sorted(said) if gui.german(text) == text]
check("for all %d texts" % len(said), len(said) > 50 and not missing)
for text in missing:
    print("       ", repr(text))
check("with the values in it",
      gui.german("There is a key 'Anna' already, a revoked one keeps its name too")
      == "Einen Schlüssel „Anna“ gibt es schon. Auch ein gesperrter behält seinen Namen.")


# ---------------------------------------------------------------- the card reader

print("Card reader")
prompts = sorted(text for text in spoken("tcos_card.py", ("print",)) if text.startswith("\a"))
seen = []


def at_the_reader(job):
    for prompt in prompts:
        job.say(prompt)
        seen.append(job.view(0)["reader"])
    job.say("The PIN is right.")
    seen.append(job.view(0)["reader"])
    job.say(prompts[0])
    raise release.Problem("cancelled")


job = gui.Job("card", at_the_reader)
job._run()
check("the page says what to type in", len(prompts) == 3
      and all(text and "am Kartenleser" in text and "\a" not in text for text in seen[:3]))
check("until it is done", seen[3] is None)
check("or has failed", job.view(0)["reader"] is None and job.state == "failed")


# ---------------------------------------------------------------- the server

print("Page")
page = gui.page()
check("put together", "{{" not in page and '<dialog id="hwDlg">' in page
      and "function hwFill(" in page and "--card:" in page)
ids = set(re.findall(r'\bid="(\w+)"', page))
used = set(re.findall(r"\$\('(\w+)'\)", page[page.rindex("<script>"):]))
check("nothing missing that its script looks for", used <= ids)
for name in sorted(used - ids):
    print("       ", name)

print("Access")
server = gui.Server(0)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port


def ask(path, body=None, **headers):
    request = urllib.request.Request(
        base + path, None if body is None else json.dumps(body).encode(),
        {name.replace("_", "-"): value for name, value in headers.items()})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, answer.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8")


check("only from this computer", server.server_address[0] == "127.0.0.1")
check("the page itself has no secret", server.token not in ask("/")[1])
check("without the token", ask("/api/job/0")[0] == 403)
check("with a wrong one", ask("/api/job/0", X_Token="x")[0] == 403)
check("with the right one", ask("/api/job/0", X_Token=server.token)[0] == 200)
check("by a foreign name", ask("/api/job/0", X_Token=server.token, Host="evil.example")[0] == 403)
check("no order without it", ask("/api/quit", {})[0] == 403)
check("no other file", ask("/scripts/release.py", X_Token=server.token)[0] == 404)

server.begin(lambda _: gui.Job("one", lambda job: job.ask("?")), {})
check("one at a time", ask("/api/version", {"version": "9"}, X_Token=server.token)[0] == 400)
ask("/api/answer", {"yes": True}, X_Token=server.token)
for _ in range(100):
    if server.job.state != "running":
        break
    time.sleep(0.02)
check("until it has been answered", server.job.state == "done" and server.job.result is True)
server.shutdown()

print("PASSED" if not failures else "FAILED: %d" % failures)
sys.exit(1 if failures else 0)
