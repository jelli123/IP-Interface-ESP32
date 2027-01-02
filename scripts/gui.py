"""Keys, releases and new devices in the browser.

    python scripts/gui.py

Opens a page that only this computer can reach. Three parts:

    Schluessel          who may sign a release: add, list, revoke
    Release             set the version, build, sign
    Geraet vorbereiten  write firmware and settings to a device over USB

The work is done by release.py and device.py. Nothing is committed or pushed
from here, the page shows the commands for that.

The page is scripts/gui.html. Its dialog for the hardware profile is the one of
the dashboard, taken out of src/index_html.h, so that there is only one.
"""

import argparse
import glob
import hmac
import http.server
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import webbrowser

import release
from release import ROOT, Problem

try:
    import device
except ImportError:
    # Not in the Python this was started with. PlatformIO's own has it all.
    python = os.path.join(os.path.dirname(os.path.realpath(release.platformio())),
                          "python.exe" if os.name == "nt" else "python")
    if os.environ.get("SBIP_GUI") or not os.path.isfile(python):
        sys.exit("pyserial is missing - install it with: pip install pyserial")
    try:
        sys.exit(subprocess.call([python, os.path.abspath(__file__)] + sys.argv[1:],
                                 env=dict(os.environ, SBIP_GUI="1")))
    except KeyboardInterrupt:
        sys.exit()

PAGE = os.path.join(ROOT, "scripts", "gui.html")
DASHBOARD = os.path.join(ROOT, "src", "index_html.h")
PROFILES = os.path.join(ROOT, "profiles")
# What was filled in last time, without the passwords.
LAST = os.path.join(os.path.dirname(release.KEY_FILE), "device.json")

MAX_BODY = 65536

# release.py and device.py speak English, the page German. Whatever is not in
# here is shown as it is, test/gui_test.py looks for what is missing.
GERMAN = [(re.compile(pattern + r"\Z", re.S), text) for pattern, text in [
    # The key list
    (r"include/firmware_keys\.h does not look like this script wrote it\..*",
     r"include/firmware_keys.h wurde von Hand geändert. Was sich geändert hat, zeigt: "
     r"git log -p include/firmware_keys.h"),
    (r"The name takes up to 24 letters.*",
     r"Der Name darf bis zu 24 Buchstaben, Ziffern, Leerzeichen, Punkte und Striche haben."),
    (r"There is a key '(.+)' already, a revoked one keeps its name too",
     r"Einen Schlüssel „\1“ gibt es schon. Auch ein gesperrter behält seinen Namen."),
    (r"This key is in the list already, as '(.+?)'.*",
     r"Dieser Schlüssel steht schon in der Liste, als „\1“."),
    (r"The key in (.+) is not in include/firmware_keys\.h.*",
     r"Der Schlüssel in \1 steht nicht in der Liste. Kein Gerät würde ihn annehmen."),
    (r"The key '(.+)' was revoked on (.+) and does not sign any more",
     r"Der Schlüssel „\1“ ist seit \2 gesperrt und signiert nicht mehr."),
    (r"There is no key '(.*)', see --keys", r"Einen Schlüssel „\1“ gibt es nicht."),
    (r"'(.+)' was revoked on (.+) already", r"„\1“ ist schon seit \2 gesperrt."),
    (r"'(.+)' is the only key\. .*",
     r"„\1“ ist der einzige Schlüssel. Ohne einen zweiten könnte niemand das Release "
     r"signieren, das ihn sperrt. Zuerst also einen weiteren anlegen."),

    # The key file
    (r"wrong password, or not a key file", r"Falsches Passwort, oder keine Schlüsseldatei."),
    (r"The signing key is missing\. It belongs here:\n\n  (.+?)\n.*",
     r"Die Schlüsseldatei fehlt. Sie gehört nach \1 – aus dem Passwortmanager oder vom "
     r"USB-Stick dorthin kopieren."),
    (r"(.+) exists already and is not overwritten",
     r"\1 gibt es schon und wird nicht überschrieben."),
    (r"The password needs at least (\d+) characters",
     r"Das Passwort braucht mindestens \1 Zeichen."),
    (r"openssl could not create the key", r"openssl konnte den Schlüssel nicht erzeugen."),
    (r"(.+) cannot be read back", r"\1 lässt sich nicht zurücklesen."),
    (r"openssl not found.*", r"openssl fehlt auf diesem Rechner."),

    # The card
    (r"cannot start the card helper: (.*)", r"Das Kartenprogramm startet nicht: \1"),
    (r"the card helper failed", r"Das Kartenprogramm ist abgebrochen."),
    (r"Card: pcscd is not running", r"Der Kartendienst pcscd läuft nicht."),
    (r"Card: no card reader found", r"Kein Kartenleser gefunden."),
    (r"Card: no card in the reader", r"Es steckt keine Karte im Leser."),
    (r"Card: the card does not answer.*", r"Die Karte antwortet nicht. Steckt sie richtig herum?"),
    (r"Card: the card has been removed", r"Die Karte wurde herausgezogen."),
    (r"Card: another program keeps the card.*",
     r"Ein anderes Programm gibt die Karte nicht frei. Karte herausziehen und wieder einstecken."),
    (r"Another program is reading the card, waiting for it \(up to (\d+) s\)",
     r"Ein anderes Programm liest gerade die Karte. Es geht gleich weiter (höchstens \1 s)."),
    (r"Card: pcscd refuses access.*",
     r"pcscd verweigert den Zugriff. Die GUI aus einem Terminal des Desktops starten."),
    (r"Card: libpcsclite is missing.*", r"libpcsclite fehlt. Das Paket pcscd installieren."),
    (r"Card: the card gave no answer", r"Die Karte hat nicht geantwortet."),
    (r"Card: this is not a TCOS card with the IDKey application",
     r"Das ist keine TCOS-Karte mit der IDKey-Anwendung."),
    (r"Card: this card has no PIN yet", r"Diese Karte hat noch keine PIN."),
    (r"Card: the PIN of this card is locked", r"Die PIN dieser Karte ist gesperrt."),
    (r"Card: only one attempt at the PIN is left.*",
     r"Die PIN hat nur noch einen Versuch, und der wird hier nicht riskiert. Einmal richtig "
     r"eingegeben, wo die Karte sonst benutzt wird, sind es wieder drei."),
    (r"Card: this reader has no pin pad",
     r"Dieser Leser hat kein eigenes Tastenfeld. Die PIN wird nur dort eingegeben."),
    (r"Card: no PIN within (\d+) seconds", r"Innerhalb von \1 Sekunden kam keine PIN."),
    (r"Card: cancelled at the reader", r"Am Kartenleser abgebrochen."),
    (r"Card: wrong PIN - the card is locked now", r"Falsche PIN. Die Karte ist jetzt gesperrt."),
    (r"Card: wrong PIN, attempts left: (\d+)", r"Falsche PIN. Noch \1 Versuche."),
    (r"Card: the PIN was not accepted \((.+)\)", r"Die PIN wurde nicht angenommen (\1)."),
    (r"Card: the two entries of the new PIN differ",
     r"Die neue PIN war beim zweiten Mal eine andere. Es bleibt alles, wie es war."),
    (r"Card: a PIN has 6 to 8 digits", r"Eine PIN hat 6 bis 8 Ziffern."),
    (r"Card: this reader does not take the PIN that way",
     r"Dieser Kartenleser nimmt die PIN auf diesem Weg nicht an."),
    (r"Card: this reader cannot set a PIN with its pin pad",
     r"Dieser Kartenleser kann mit seinem Tastenfeld keine PIN setzen."),
    (r"Card: this is not the card from before", r"Im Leser steckt jetzt eine andere Karte."),
    (r"Card: the card does not sign with slot (\d) \((.+)\)",
     r"Die Karte signiert nicht mit Platz \1 (\2)."),
    (r"Card: this card does not hold the key", r"Der Schlüssel ist nicht auf dieser Karte."),
    (r"Card: the card answers (.+) to '(.+)'", r"Die Karte antwortet mit \1 (\2)."),
    (r"Card: the card stores this key in a way.*",
     r"Die Karte legt diesen Schlüssel anders ab, als es hier bekannt ist."),
    (r"Card: not sent, this could change the card: (.*)",
     r"Nicht gesendet, das könnte die Karte verändern: \1"),
    (r"Card (\d+) holds none of the keys in.*",
     r"Auf der Karte \1 ist keiner der Schlüssel aus der Liste. Erst unter „Schlüssel“ "
     r"hinzufügen."),
    (r"Card (\d+) has (\w+) attempts at the PIN left.*",
     r"Die Karte \1 hat zu wenige PIN-Versuche übrig. Der letzte wird hier nicht riskiert."),
    (r"Card (\d+), key '(.+)'\. The PIN is asked for after the build\.",
     r"Karte \1, Schlüssel „\2“. Die PIN kommt nach dem Bauen."),
    (r"\a?Enter the PIN at the card reader \(attempts left: (\d+), time: (\d+) s\)",
     r"Jetzt die PIN am Kartenleser eingeben. Noch \1 Versuche, \2 Sekunden Zeit."),
    (r"\a?At the card reader: new PIN .*time: (\d+) s\)",
     r"Jetzt am Kartenleser: neue PIN (6 bis 8 Ziffern), OK, dieselbe noch einmal, OK. "
     r"\1 Sekunden Zeit."),
    (r"\a?At the card reader: old PIN.*attempts left: (\d+), time: (\d+) s\)",
     r"Jetzt am Kartenleser: alte PIN, OK, neue PIN (6 bis 8 Ziffern), OK, die neue noch "
     r"einmal, OK. Noch \1 Versuche, \2 Sekunden Zeit."),
    (r"The PIN belongs to the whole card\..* card (\d+)\?",
     r"Die PIN gilt für die ganze Karte. Öffnet sie noch etwas anderes, etwa eine Festplatte, "
     r"gilt die neue PIN auch dort. Die Schlüssel bleiben, wie sie sind.\n\n"
     r"Die PIN der Karte \1 ändern?"),
    (r"the PIN stays as it is", r"Die PIN bleibt, wie sie ist."),
    (r"The PIN is right\.", r"Die PIN stimmt."),
    (r"The PIN of card (\d+) is set\.", r"Die PIN der Karte \1 ist gesetzt."),
    (r"One signature as a test\.", r"Eine Signatur zur Probe."),
    (r"The signature of the card does not fit its key.*",
     r"Die Signatur der Karte passt nicht zu ihrem Schlüssel. Nichts hinzugefügt."),
    (r"slot (.+) holds no key", r"Auf Platz \1 liegt kein Schlüssel."),
    (r"If this card opens anything else.*",
     r"Falls diese Karte noch etwas anderes öffnet, etwa eine Festplatte, dann sehr "
     r"wahrscheinlich mit dem Schlüssel auf Platz 1. Zum Signieren braucht es dann eine "
     r"eigene Karte.\n\nIst diese Karte nur zum Signieren da?"),

    # The release
    (r"cancelled", r"Abgebrochen."),
    (r"nothing was signed", r"Nichts signiert."),
    (r"nothing was added", r"Nichts hinzugefügt."),
    (r"A version is digits with dots in between, like (.+)",
     r"Eine Version besteht aus Zahlen mit Punkten dazwischen, etwa \1."),
    (r"Version (.+) is not above (.+), the last release\..*",
     r"Version \1 liegt nicht über \2, dem letzten Release. Geräte würden sie nicht annehmen."),
    (r"FIRMWARE_VERSION (.+): only digits and dots can be signed",
     r"Version \1: Nur Ziffern und Punkte lassen sich signieren."),
    (r"FIRMWARE_VERSION not found.*", r"FIRMWARE_VERSION fehlt in include/interface_config.h."),
    (r"unknown environment\(s\): (.*)", r"Unbekannte Umgebung: \1"),
    (r"No signing key yet\..*",
     r"Es gibt noch keinen Schlüssel. Unter „Schlüssel“ einen anlegen."),
    (r"These are not committed\. A release has to be built from what is:\n\n(.*)",
     r"Das ist noch nicht committet, ein Release entsteht nur aus committeten Quellen:\n\n\1"),
    (r"not a git repository.*", r"Das ist kein Git-Repository."),
    (r"platformio not found.*", r"PlatformIO fehlt auf diesem Rechner."),
    (r"Devices with version (.+) do not know the key '(.+)' yet.* sign this one with: (.*)",
     r"Geräte mit Version \1 kennen den Schlüssel „\2“ noch nicht und würden das Update "
     r"ablehnen. Sie lernen ihn mit diesem Release kennen. Signieren muss also noch: \3"),
    (r"Devices with version (.+) know none of the keys.*",
     r"Geräte mit Version \1 kennen keinen der noch gültigen Schlüssel. Online lehnen sie "
     r"dieses Update ab, jedes braucht einmal einen Upload von Hand.\n\nTrotzdem signieren?"),
    (r"Version (.+) will trust these keys:", r"Version \1 vertraut diesen Schlüsseln:"),
    (r"(  .+)  NEW since the last release", r"\1  neu seit dem letzten Release"),
    (r"(  .+)  REVOKED on (.+)", r"\1  gesperrt am \2"),
    (r"Building: (.*)", r"Baue: \1"),
    (r"the build failed - nothing was signed",
     r"Das Bauen ist fehlgeschlagen. Nichts signiert."),
    (r"(.+) does not hold version (.+) - build it first",
     r"Das gebaute Image hat nicht Version \2. Bitte neu bauen."),
    (r"(.+) was built from sources that are not committed - not signed",
     r"\1 wurde aus nicht committeten Quellen gebaut und wird nicht signiert."),
    (r"(.+) was built before include/firmware_keys\.h changed - build it again",
     r"\1 wurde gebaut, bevor sich die Schlüsselliste geändert hat. Bitte neu bauen."),
    (r"the signature of (.+) does not fit - not written",
     r"Die Signatur von \1 passt nicht. Nichts geschrieben."),
    (r"nothing for the manifest - it stays as it is",
     r"Nichts für das Manifest dabei, es bleibt, wie es ist."),
    (r"  ! (.+) is already committed - bump FIRMWARE_VERSION",
     r"  ! \1 ist schon committet. Die Version erhöhen."),

    # The device
    (r"There is a control character in: (.*)", r"Unerlaubtes Steuerzeichen in: \1"),
    (r"These settings are too long for the device",
     r"Diese Voreinstellungen sind zu lang für das Gerät."),
    (r"esptool did not get through to the device",
     r"Keine Verbindung zum Gerät. Die BOOT-Taste halten, kurz RST drücken, BOOT loslassen "
     r"und noch einmal versuchen. Ein offener serieller Monitor belegt den Anschluss."),
    (r"The firmware on this device does not take settings over USB\nyet\..*",
     r"Die Firmware auf diesem Gerät kennt Voreinstellungen über USB noch nicht. Bitte die "
     r"Firmware mitschreiben."),
]]


def german(text):
    for pattern, translation in GERMAN:
        match = pattern.match(text)
        if match:
            return match.expand(translation)
    return text


class Job:
    """Something that takes a while. There is only ever one."""

    def __init__(self, title, task):
        self.title, self.state = title, "running"
        self.lines, self.error, self.result = [], "", None
        self.question = None
        self.reader = None      # what to type in at the card reader right now
        self._answered, self._answer = threading.Event(), False
        self._task = task

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self.result = self._task(self)
            self.state = "done"
        except Problem as problem:
            self.error, self.state = german(str(problem)), "failed"
            if isinstance(problem, release.NotSigned):
                self.result = {"built": True}
        except Exception as error:      # so that the page does not wait forever
            self.error, self.state = "%s: %s" % (type(error).__name__, error), "failed"
        self.reader = None

    def say(self, text=""):
        lines = german(str(text)).replace("\a", "")
        # The bell calls somebody to the card reader. The next line says that it is done.
        self.reader = lines if str(text).startswith("\a") else None
        self.lines += lines.split("\n")

    def ask(self, text):
        """Wait until somebody has answered on the page."""
        self._answered.clear()
        self.question = german(text)
        self._answered.wait()
        self.question = None
        return self._answer

    def answer(self, yes):
        self._answer = yes
        self._answered.set()

    def run(self, command, cwd):
        """Like subprocess.call, with the output going to the page."""
        process = subprocess.Popen(
            command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
            env=dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8"))
        with process:
            for line in process.stdout:
                self.say(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line.rstrip("\n")))
        return process.returncode

    def view(self, first):
        return {"title": self.title, "state": self.state, "error": self.error,
                "question": self.question, "reader": self.reader, "result": self.result,
                "lines": self.lines[first:], "next": len(self.lines)}


# ---------------------------------------------------------------- what the page asks for

def read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def state(_):
    version = release.firmware_version()
    previous = release.previous_release(version)
    return {
        "version": version,
        "released": release.released_version(),
        "changed": release.uncommitted(),
        "keys": [{
            "name": key.name,
            "card": release.on_card(key.pem),
            "fingerprint": release.fingerprint(key.pem)[:16],
            "revoked": key.revoked,
            "new": release.key_note(key, previous).startswith("NEW"),
        } for key in release.read_keys()],
        "key_file": release.KEY_FILE,
        "has_key_file": os.path.exists(release.KEY_FILE),
        "min_password": release.MIN_PASSWORD,
        "envs": release.environments(),
        "manifest": read_json(os.path.join(release.RELEASE_DIR, "manifest.json")),
    }


def devices(_):
    return {
        "ports": device.ports(),
        "profiles": {os.path.basename(path)[:-5]: read_json(path)
                     for path in sorted(glob.glob(os.path.join(PROFILES, "*.json")))},
        "last": read_json(LAST),
    }


def new_key(body):
    name, password = body["name"].strip(), body["password"]

    def task(job):
        keys = release.read_keys()
        release.check_name(name, keys)
        release.add_key(name, release.create_key_file(release.KEY_FILE, password), keys)
        return {"added": name, "file": release.KEY_FILE}
    return Job("Schlüssel anlegen", task)


def card_view(card):
    names = {key.pem: key.name for key in release.read_keys()}
    return {"card": card["card"], "tries": card["tries"], "slots": [
        {"slot": slot, "fingerprint": release.fingerprint(pem)[:16], "name": names.get(pem)}
        for slot, pem in sorted(card["keys"].items())]}


def read_card(_):
    return Job("Karte lesen", lambda job: card_view(release.card_info()))


def set_card_pin(_):
    def task(job):
        def now():
            try:
                return card_view(release.card_info())
            except Problem:     # pulled out already, which changes nothing about the PIN
                return {}

        card = release.card_info()
        try:
            release.set_pin(card, job.ask)
        except Problem:
            job.result = now()  # a wrong PIN has cost an attempt
            raise
        return dict(now(), pin="first" if card["tries"] is None else "new")
    return Job("PIN der Karte", task)


def add_card(body):
    name, slot = body["name"].strip(), body["slot"]

    def task(job):
        keys = release.read_keys()
        release.check_name(name, keys)
        pem = release.card_key(release.card_info(), slot, job.ask)
        release.check_new(pem, keys)
        release.try_card(pem)
        release.add_key(name, pem, keys)
        return {"added": name}
    return Job("Schlüssel von der Karte übernehmen", task)


def revoke(body):
    def task(job):
        key, others = release.revoke(body["name"])
        return {"revoked": key.name, "others": others}
    return Job("Schlüssel sperren", task)


def set_version(body):
    def task(job):
        release.set_version(body["version"].strip())
        return {"version": release.firmware_version()}
    return Job("Version setzen", task)


def make_release(body):
    def task(job):
        def get_signer(keys):
            if body["card"]:
                return release.SmartCard(keys, lambda: job.ask(
                    "Bereit zum Signieren. Steckt die Karte? Danach fragt der Kartenleser "
                    "nach der PIN."))
            release.require_key_file(release.KEY_FILE)
            return release.KeyFile(release.KEY_FILE, keys, body["password"])

        manifest, key = release.make_release(None, body["no_build"], get_signer, job.ask, job.run)
        return {"version": manifest["version"], "key": key.name}
    return Job("Release signieren" if body["no_build"] else "Release bauen und signieren", task)


def prepare(body):
    settings = body["settings"]

    def remember():
        kept = dict(settings)
        for key in ("wifi", "login"):
            kept[key] = dict(kept.get(key) or {}, password=None)
        os.makedirs(os.path.dirname(LAST), mode=0o700, exist_ok=True)
        with open(LAST, "w", encoding="utf-8") as handle:
            json.dump(kept, handle, indent=2)

    def task(job):
        image = device.preset(settings)
        env = release.environments()[0] if body["firmware"] else None
        if not env and not image:
            raise Problem("Es ist nichts eingetragen.")
        remember()

        if env and job.run([release.platformio(), "run", "-e", env], cwd=ROOT) != 0:
            raise Problem("Das Bauen ist fehlgeschlagen. Auf das Gerät wurde nichts geschrieben.")
        device.write(body["port"], env, image, job.run)
        job.say("\nDas Gerät startet:")
        return dict(device.start(body["port"], job.say), expected=bool(image))
    return Job("Gerät vorbereiten", task)


READ = {"/api/state": state, "/api/devices": devices}
START = {"/api/key": new_key, "/api/card": read_card, "/api/card/key": add_card,
         "/api/card/pin": set_card_pin, "/api/revoke": revoke, "/api/version": set_version,
         "/api/release": make_release, "/api/prepare": prepare}


# ---------------------------------------------------------------- the page

def cut(text, start, end, keep_end=False):
    at = text.index(start)
    to = text.index(end, at + len(start))
    return text[at:to + len(end)] if keep_end else text[at + len(start):to]


def page():
    """gui.html with the look and the hardware dialog of the dashboard."""
    with open(DASHBOARD, "r", encoding="utf-8-sig") as handle:
        dashboard = handle.read()
    with open(PAGE, "r", encoding="utf-8") as handle:
        text = handle.read()

    for mark, part in {
        "/*{{STYLE}}*/": cut(dashboard, "<style>", "</style>"),
        "<!--{{HARDWARE DIALOG}}-->": cut(dashboard, '<dialog id="hwDlg">', "</dialog>", True),
        "/*{{HARDWARE SCRIPT}}*/": cut(dashboard, "// --- Hardware-Profil ---",
                                       "/* --- Geraeteidentitaet"),
    }.items():
        text = text.replace(mark, part)
    return text


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "sbip"

    def log_message(self, *args):
        pass

    def reply(self, status, content, kind="application/json"):
        data = (content if isinstance(content, str) else json.dumps(content)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def refused(self):
        """Other pages in the same browser can send requests here as well."""
        # A foreign name that resolves to this computer, see DNS rebinding.
        if self.headers.get("Host") != "127.0.0.1:%d" % self.server.server_port:
            self.reply(403, {"error": "wrong host"})
        elif self.path != "/" and not hmac.compare_digest(
                self.headers.get("X-Token", "").encode("utf-8"), self.server.token.encode()):
            self.reply(403, {"error": "Diese Seite gehört zu einem früheren Start. Bitte die "
                                      "Adresse aus dem Terminal öffnen."})
        else:
            return False
        return True

    def guarded(self, function, *args):
        try:
            self.reply(200, function(*args))
        except Problem as problem:
            self.reply(400, {"error": german(str(problem))})
        except (KeyError, AttributeError, TypeError, ValueError) as error:
            self.reply(400, {"error": "%s: %s" % (type(error).__name__, error)})

    def do_GET(self):
        if self.refused():
            return
        if self.path == "/":
            self.reply(200, page(), "text/html")
        elif self.path in READ:
            self.guarded(READ[self.path], None)
        elif re.fullmatch(r"/api/job/\d+", self.path):
            job = self.server.job
            self.reply(200, job.view(int(self.path[9:])) if job else {"state": "none"})
        else:
            self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.refused():
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self.reply(413, {"error": "too long"})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self.reply(400, {"error": "not JSON"})
            return

        if self.path in START:
            self.guarded(self.server.begin, START[self.path], body)
        elif self.path == "/api/answer":
            if self.server.job:
                self.server.job.answer(body.get("yes") is True)
            self.reply(200, {})
        elif self.path == "/api/quit":
            self.reply(200, {})
            threading.Thread(target=self.server.shutdown).start()
        else:
            self.reply(404, {"error": "not found"})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port):
        super().__init__(("127.0.0.1", port), Handler)
        self.token = secrets.token_urlsafe(24)
        self.job = None
        self._lock = threading.Lock()

    @property
    def url(self):
        # Behind a '#' it stays in the browser.
        return "http://127.0.0.1:%d/#%s" % (self.server_port, self.token)

    def begin(self, make, body):
        with self._lock:
            if self.job and self.job.state == "running":
                raise Problem("Es läuft noch etwas: " + self.job.title)
            self.job = make(body)
            release.say = self.job.say
            self.job.start()
        return {}


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-browser", action="store_true", help="only print the address")
    ap.add_argument("--port", type=int, default=0, help="default: any that is free")
    args = ap.parse_args()

    server = Server(args.port)
    print("The page is open at\n\n  %s\n\nEnd with Ctrl+C, or on the page." % server.url,
          flush=True)
    if not args.no_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
